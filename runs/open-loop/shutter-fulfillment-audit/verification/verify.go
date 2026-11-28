//go:build ignore

// Offline verification of archived bidder commitments and the Shutter fulfillment comparison keys.
// Run from the pinned mev-commit/p2p module, against a private copy of the stopped bidder's Pebble database.
package main

import (
	"bufio"
	"bytes"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"github.com/cockroachdb/pebble"
	"github.com/ethereum/go-ethereum/common"
	"github.com/ethereum/go-ethereum/crypto"
	pc "github.com/primev/mev-commit/p2p/pkg/crypto"
	enc "github.com/primev/mev-commit/p2p/pkg/preconfirmation/encryptor"
	"github.com/primev/mev-commit/p2p/pkg/preconfirmation/store"
	"github.com/vmihailenco/msgpack/v5"
)

type readyInfo struct {
	Topology struct {
		Self struct {
			Address string `json:"Ethereum Address"`
		} `json:"self"`
	} `json:"bidder_topology"`
	Config struct {
		Providers  map[string]string `json:"providers"`
		Settlement map[string]string `json:"settlement"`
	} `json:"pinned_contracts"`
}
type inclusion struct {
	Block  int64    `json:"target_block"`
	Hashes []string `json:"bid_order"`
}
type traceRow struct {
	Fields []string `json:"fields"`
}
type vote struct {
	Provider         common.Address
	Signature        string
	Block            int64
	Hashes           string
	Run              string
	Contract, Bidder common.Address
}

func check(err error) {
	if err != nil {
		panic(err)
	}
}
func require(ok bool, message string) {
	if !ok {
		panic(message)
	}
}
func readJSON(path string, out any) {
	b, e := os.ReadFile(path)
	check(e)
	check(json.Unmarshal(b, out))
}
func normalized(parts []string) string {
	list := make([]string, len(parts))
	for i, s := range parts {
		h := strings.TrimPrefix(strings.ToLower(s), "0x")
		require(len(h) == 64, "invalid hash")
		_, e := hex.DecodeString(h)
		check(e)
		list[i] = h
	}
	return strings.Join(list, ",")
}
func signer(digest, sig []byte) common.Address {
	s := bytes.Clone(sig)
	require(len(s) == 65, "bad signature length")
	if s[64] >= 27 {
		s[64] -= 27
	}
	pub, e := crypto.SigToPub(digest, s)
	check(e)
	require(crypto.VerifySignature(crypto.FromECDSAPub(pub), digest, s[:64]), "invalid signature")
	return crypto.PubkeyToAddress(*pub)
}

func main() {
	dbPath := flag.String("bidder-db", "", "private copy of stopped bidder's Pebble database")
	matrix := flag.String("matrix", "", "original matrix directory")
	flag.Parse()
	require(*dbPath != "" && *matrix != "", "specify -bidder-db and -matrix")
	dirs, e := filepath.Glob(filepath.Join(*matrix, "shutter-*", "attempt-*", "native", "inclusion-checks.json"))
	check(e)
	expected := map[string]vote{}
	totalBids, bidLines := 0, 0
	for _, path := range dirs {
		native := filepath.Dir(path)
		var ready readyInfo
		readJSON(filepath.Join(native, "ready.json"), &ready)
		var manifest map[string]inclusion
		readJSON(path, &manifest)
		addr := common.HexToAddress(ready.Config.Settlement["PreconfManager"])
		bidder := common.HexToAddress(ready.Topology.Self.Address)
		require(addr != (common.Address{}) && bidder != (common.Address{}), "missing public account")
		providers := map[common.Address]bool{}
		for _, p := range ready.Config.Providers {
			providers[common.HexToAddress(p)] = true
		}
		require(len(providers) == 3, "unexpected provider list")
		byID := map[string]map[common.Address]bool{}
		seenBids := map[string]bool{}
		f, e := os.Open(filepath.Join(native, "protocol-trace.jsonl"))
		check(e)
		s := bufio.NewScanner(f)
		s.Buffer(make([]byte, 4096), 1048576)
		for s.Scan() {
			var row traceRow
			check(json.Unmarshal(s.Bytes(), &row))
			a := row.Fields
			if a[1] != "vote" && a[1] != "bid" {
				continue
			}
			block, e := strconv.ParseInt(a[3], 10, 64)
			check(e)
			hashes := normalized(strings.Split(a[len(a)-1], ","))
			id := fmt.Sprintf("%d-0x%s", block, strings.Split(hashes, ",")[0])
			insp, ok := manifest[id]
			require(ok && insp.Block == block && normalized(insp.Hashes) == hashes, "unexpected inclusion check key or order")
			if a[1] == "bid" {
				require(!seenBids[id], "duplicate bid")
				seenBids[id] = true
				bidLines++
				continue
			}
			v := vote{common.HexToAddress(a[5]), a[7], block, hashes, filepath.Base(filepath.Dir(filepath.Dir(native))), addr, bidder}
			require(providers[v.Provider], "non-member vote")
			if _, ok := byID[id]; !ok {
				byID[id] = map[common.Address]bool{}
			}
			byID[id][v.Provider] = true
			old, ok := expected[a[6]]
			require(!ok || v == old, "inconsistent vote repeated across Keypers/runs")
			expected[a[6]] = v
		}
		check(s.Err())
		check(f.Close())
		for id := range manifest {
			require(seenBids[id] && len(byID[id]) == 3, "bid lacks three provider signatures")
			totalBids++
		}
	}
	require(totalBids > 0 && len(expected) == 3*totalBids, "unexpected signature count")
	db, e := pebble.Open(*dbPath, &pebble.Options{ReadOnly: true})
	check(e)
	defer db.Close()
	it, e := db.NewIter(&pebble.IterOptions{LowerBound: []byte("cm/"), UpperBound: []byte("cm0")})
	check(e)
	defer it.Close()
	done := map[string]bool{}
	stored := 0
	testedCounterfactual := 0
	for it.First(); it.Valid(); it.Next() {
		stored++
		k := it.Key()
		require(len(k) >= 32, "invalid bidder store key")
		dig := hex.EncodeToString(k[len(k)-32:])
		expect, ok := expected[dig]
		if !ok {
			continue
		}
		msg, e := it.ValueAndErr()
		check(e)
		var c store.Commitment
		check(msgpack.Unmarshal(msg, &c))
		p := c.PreConfirmation
		require(p != nil && p.Bid != nil, "missing commitment payload")
		bid := p.Bid
		require(bid.BlockNumber == expect.Block && normalized(strings.Split(bid.TxHash, ",")) == expect.Hashes, "signed fields do not match audit key")
		bd, e := enc.ComputeDomainSeparator("PreConfBid", big.NewInt(31338), expect.Contract)
		check(e)
		pd, e := enc.ComputeDomainSeparator("OpenedCommitment", big.NewInt(31338), expect.Contract)
		check(e)
		bh, e := enc.GetBidHash(bid, bd)
		check(e)
		require(bytes.Equal(bh, bid.Digest) && signer(bh, bid.Signature) == expect.Bidder, "bid verification failed")
		key, e := pc.BN254PublicKeyFromBytes(p.SharedSecret)
		check(e)
		ph, e := enc.GetPreConfirmationHash(p, key, pd)
		check(e)
		require(hex.EncodeToString(ph) == dig && bytes.Equal(ph, p.Digest) && hex.EncodeToString(p.Signature) == expect.Signature, "provider digest or signature differs from Keyper archive")
		require(signer(ph, p.Signature) == expect.Provider && common.BytesToAddress(p.ProviderAddress) == expect.Provider, "provider signature/address mismatch")
		require(!done[dig], "duplicate bidder record")
		done[dig] = true
		// Negative controls: small changes to the certified fields must change the bidder digest.
		bid.BlockNumber++
		altered, e := enc.GetBidHash(bid, bd)
		check(e)
		require(!bytes.Equal(bh, altered), "changed block gives same hash")
		bid.BlockNumber--
		parts := strings.Split(bid.TxHash, ",")
		if len(parts) > 1 {
			parts[0], parts[1] = parts[1], parts[0]
			bid.TxHash = strings.Join(parts, ",")
			altered, e = enc.GetBidHash(bid, bd)
			check(e)
			require(!bytes.Equal(bh, altered), "changed order gives same hash")
			testedCounterfactual++
		}
	}
	check(it.Error())
	fmt.Printf("runs=%d bids=%d traced_bids=%d expected_provider_commitments=%d verified=%d changed_height_checked=%d changed_order_checked=%d other_database_commitments=%d\n", len(dirs), totalBids, bidLines, len(expected), len(done), len(done), testedCounterfactual, stored-len(done))
	require(len(done) == len(expected), "archive is incomplete")
}
