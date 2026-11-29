// Verify the public evidence from a Common Registration single-node failure run.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/LiamTang827/pinomarket/internal/live"
	"github.com/LiamTang827/pinomarket/threshold"
	cmed "github.com/cometbft/cometbft/crypto/ed25519"
	cmtjson "github.com/cometbft/cometbft/libs/json"
	coretypes "github.com/cometbft/cometbft/rpc/core/types"
	cmtypes "github.com/cometbft/cometbft/types"
	"github.com/ethereum/go-ethereum/common"
	"github.com/ethereum/go-ethereum/common/hexutil"
	"github.com/ethereum/go-ethereum/crypto"
)

type fault struct {
	VictimIndex     int       `json:"victim_index"`
	ExitConfirmedAt time.Time `json:"exit_confirmed_at"`
	PostExitHeight  int64     `json:"post_exit_height"`
}

type committeeBatch struct {
	live.EVMBatch
	Digest     common.Hash     `json:"digest"`
	Signatures []hexutil.Bytes `json:"signatures"`
	Signers    []string        `json:"signers"`
}

type commitEvidence struct {
	Height    int64                `json:"height"`
	BlockHash string               `json:"block_hash"`
	AppHash   string               `json:"app_hash"`
	Votes     map[string]time.Time `json:"verified_commit_votes"`
}

type replayEvidence struct {
	Commits      []commitEvidence            `json:"post_exit_commits"`
	RevealHeight int64                       `json:"reveal_height"`
	ShareHeights map[string]map[string]int64 `json:"share_heights_by_order_and_member"`
}

func readRPC[T any](dir, method string, height int64) (*T, error) {
	path := filepath.Join(dir, "comet", fmt.Sprintf("%s-%d.json", method, height))
	var envelope struct {
		Result json.RawMessage `json:"result"`
		Error  json.RawMessage `json:"error"`
	}
	if err := live.ReadJSON(path, &envelope); err != nil {
		return nil, fmt.Errorf("read %s: %w", path, err)
	}
	if len(envelope.Result) == 0 || bytes.Equal(envelope.Result, []byte("null")) ||
		(len(envelope.Error) != 0 && !bytes.Equal(envelope.Error, []byte("null"))) {
		return nil, fmt.Errorf("RPC evidence missing result at %s", path)
	}
	var result T
	if err := cmtjson.Unmarshal(envelope.Result, &result); err != nil {
		return nil, fmt.Errorf("decode %s: %w", path, err)
	}
	return &result, nil
}

func replayCommitted(dir string, m live.Manifest, snapshot *live.State, stopped fault, barriers map[int64]string) (*replayEvidence, error) {
	members := map[string]string{}
	validators := make([]*cmtypes.Validator, 0, len(m.Peers))
	for _, peer := range m.Peers {
		pub := cmed.PubKey(peer.ValidatorKey)
		if members[string(pub.Address())] != "" {
			return nil, fmt.Errorf("duplicate CometBFT validator key")
		}
		members[string(pub.Address())] = peer.ID
		validators = append(validators, cmtypes.NewValidator(pub, 1))
	}
	set := cmtypes.NewValidatorSet(validators)
	validatorsHash := set.Hash()
	victim := m.Peers[stopped.VictimIndex].ID
	// Height H+1 may already have been in progress when a process exit
	// was observed at H. Require clean surviving votes starting at H+2.
	firstPostExit := stopped.PostExitHeight + 2
	var lastBlockID cmtypes.BlockID
	replay := live.NewState(m)
	evidence := &replayEvidence{ShareHeights: map[string]map[string]int64{}}
	for h := int64(1); h <= snapshot.Height+1; h++ {
		commit, err := readRPC[coretypes.ResultCommit](dir, "commit", h)
		if err != nil {
			return nil, err
		}
		block, err := readRPC[coretypes.ResultBlock](dir, "block", h)
		if err != nil {
			return nil, err
		}
		header, sigset := commit.Header, commit.Commit
		appHash := sha256.Sum256(live.JSON(replay))
		if header == nil || sigset == nil || block.Block == nil ||
			header.Height != h || header.ChainID != m.Session ||
			!sigset.BlockID.Equals(block.BlockID) || !header.LastBlockID.Equals(lastBlockID) ||
			!bytes.Equal(header.Hash(), sigset.BlockID.Hash) ||
			!bytes.Equal(block.Block.Hash(), header.Hash()) ||
			!bytes.Equal(header.DataHash, block.Block.Data.Hash()) ||
			!bytes.Equal(header.ValidatorsHash, validatorsHash) ||
			!bytes.Equal(header.NextValidatorsHash, validatorsHash) ||
			!bytes.Equal(header.AppHash, appHash[:]) {
			return nil, fmt.Errorf("invalid block/commit/validator/app hash binding at height %d", h)
		}
		if err := set.VerifyCommit(m.Session, block.BlockID, h, sigset); err != nil {
			return nil, fmt.Errorf("verify CometBFT commit %d: %w", h, err)
		}
		lastBlockID = block.BlockID
		if h >= firstPostExit {
			votes := map[string]time.Time{}
			for _, sig := range sigset.Signatures {
				node := members[string(sig.ValidatorAddress)]
				if node == victim {
					return nil, fmt.Errorf("exited validator signed at height %d", h)
				}
				if sig.BlockIDFlag != cmtypes.BlockIDFlagCommit {
					continue
				}
				if node == "" || !votes[node].IsZero() || sig.Timestamp.Before(stopped.ExitConfirmedAt) {
					return nil, fmt.Errorf("invalid post-exit vote from %q at height %d", node, h)
				}
				votes[node] = sig.Timestamp
			}
			if len(votes) != m.Policy.Quorum {
				return nil, fmt.Errorf("height %d has %d distinct survivor votes, want %d", h, len(votes), m.Policy.Quorum)
			}
			evidence.Commits = append(evidence.Commits, commitEvidence{
				Height: h, BlockHash: fmt.Sprintf("%x", []byte(block.BlockID.Hash)),
				AppHash: fmt.Sprintf("%x", []byte(header.AppHash)), Votes: votes,
			})
		}
		// Header H+1 binds the snapshot after block H. Keep H+1 for its
		// proof, but do not apply it to the state being authenticated.
		if h == snapshot.Height+1 {
			break
		}
		for _, raw := range block.Block.Txs {
			tx, err := live.ParseTx(m, raw)
			if err != nil {
				return nil, fmt.Errorf("invalid signed protocol transaction at %d: %w", h, err)
			}
			if h >= firstPostExit && tx.Node == victim {
				return nil, fmt.Errorf("exited validator authored a transaction committed at height %d", h)
			}
			next := replay.Clone()
			if err := next.Apply(m, tx, h); err != nil {
				continue
			}
			replay = next
			if tx.Type == "execute" {
				evidence.RevealHeight = h
			}
			if tx.Type == "shares" {
				var batch live.ShareBatch
				if err := json.Unmarshal(tx.Payload, &batch); err != nil {
					return nil, err
				}
				for id := range batch.Shares {
					if evidence.ShareHeights[id] == nil {
						evidence.ShareHeights[id] = map[string]int64{}
					}
					evidence.ShareHeights[id][tx.Node] = h
				}
			}
		}
		replay.Height = h
		if expected, ok := barriers[h]; ok && expected != live.Hash(replay) {
			return nil, fmt.Errorf("archived admission barrier disagrees with committed state at height %d", h)
		}
	}
	if len(evidence.Commits) < 2 || live.Hash(replay) != live.Hash(snapshot) {
		return nil, fmt.Errorf("missing consecutive survivor commits or replay disagrees with archived snapshot")
	}
	return evidence, nil
}

func verifyBatch(m live.Manifest, state *live.State, batch committeeBatch, victimIndex int) ([]string, error) {
	lock := state.Services[0]
	if batch.Number != 1 || batch.ChainID != 31337 || batch.LockID != common.HexToHash(lock.ID) ||
		batch.Contract == (common.Address{}) ||
		len(batch.Orders) != len(state.Openings) || len(batch.Signatures) != m.Policy.Quorum ||
		len(batch.Signers) != len(batch.Signatures) || batch.Digest == (common.Hash{}) {
		return nil, fmt.Errorf("invalid EVM batch certificate envelope")
	}
	for i, order := range batch.Orders {
		o := state.Openings[i].Order
		wantTrader := common.BytesToAddress(crypto.Keccak256(m.Users[o.Owner]))
		if order.Trader != wantTrader || !order.Buy || order.AmountIn == nil || !order.AmountIn.IsInt64() ||
			order.AmountIn.Int64() != o.Quantity || order.MinOut == nil || !order.MinOut.IsInt64() ||
			order.MinOut.Int64() != o.Limit || order.Nonce == nil || order.Nonce.Sign() != 0 {
			return nil, fmt.Errorf("EVM batch order %d differs from the authenticated opening", i+1)
		}
	}
	survivors := map[common.Address]string{}
	for _, peer := range m.Peers {
		if peer.Index != victimIndex {
			survivors[common.HexToAddress(peer.EVMAddress)] = peer.ID
		}
	}
	members := []string{}
	for i, signature := range batch.Signatures {
		if len(signature) != crypto.SignatureLength || (signature[64] != 27 && signature[64] != 28) {
			return nil, fmt.Errorf("invalid EVM signature %d", i+1)
		}
		raw := slices.Clone(signature)
		raw[64] -= 27
		pub, err := crypto.SigToPub(batch.Digest[:], raw)
		if err != nil {
			return nil, fmt.Errorf("recover EVM signature %d: %w", i+1, err)
		}
		address := crypto.PubkeyToAddress(*pub)
		node := survivors[address]
		if node == "" || !common.IsHexAddress(batch.Signers[i]) || address != common.HexToAddress(batch.Signers[i]) {
			return nil, fmt.Errorf("EVM signature %d has an unexpected, duplicate or exited member", i+1)
		}
		delete(survivors, address)
		members = append(members, node)
	}
	return members, nil
}

func verifyBarriers(dir string, m live.Manifest, final *live.State, stopped fault) (map[int64]string, error) {
	barriers := map[int64]string{}
	var preExitHeight, postExitHeight int64
	for _, stage := range []string{"pre", "post"} {
		name := fmt.Sprintf("state-%s-exit.json", stage)
		var states map[string]live.State
		if err := live.ReadJSON(filepath.Join(dir, name), &states); err != nil {
			return nil, err
		}
		expected := len(m.Peers)
		if stage == "post" {
			expected--
		}
		if len(states) != expected {
			return nil, fmt.Errorf("expected %d member states in %s", expected, name)
		}
		for _, peer := range m.Peers {
			if stage == "post" && peer.Index == stopped.VictimIndex {
				continue
			}
			state, ok := states[peer.ID]
			round := state.Round
			if !ok || state.Context != m.Context || round == nil ||
				round.Number != final.Round.Number || round.OpenHeight != final.Round.OpenHeight ||
				round.CloseHeight != final.Round.CloseHeight || round.Registered || len(round.Lists) != 0 ||
				state.Height < round.OpenHeight || state.Height >= round.CloseHeight ||
				state.Active != nil || len(state.Registrations) != 0 || len(state.Services) != 0 ||
				len(state.Queue) != 0 || len(state.Openings) != 0 || len(state.Results) != 0 {
				return nil, fmt.Errorf("%s did not observe an open, unlocked admission round in %s", peer.ID, name)
			}
			hash := live.Hash(&state)
			if previous := barriers[state.Height]; previous != "" && hash != previous {
				return nil, fmt.Errorf("survivor snapshots disagree at height %d", state.Height)
			}
			barriers[state.Height] = hash
			if stage == "pre" {
				preExitHeight = max(preExitHeight, state.Height)
			} else {
				postExitHeight = max(postExitHeight, state.Height)
			}
		}
	}
	if preExitHeight > postExitHeight || postExitHeight != stopped.PostExitHeight {
		return nil, fmt.Errorf("fault height contradicts the member snapshots")
	}
	return barriers, nil
}

func verify(dir string) (map[string]any, error) {
	m, err := live.LoadManifest(filepath.Join(dir, "network"))
	if err != nil {
		return nil, err
	}
	p := m.Policy
	if p.Nodes != 5 || p.Faults != 1 || p.Quorum != 4 || p.Threshold != 3 || !p.EVM || p.DirectBatch ||
		(p.Ordering != "" && p.Ordering != live.OrderingIdentity) {
		return nil, fmt.Errorf("unexpected experiment policy: %+v", p)
	}
	var stopped fault
	var state live.State
	var batch committeeBatch
	for name, target := range map[string]any{"fault.json": &stopped, "state-final.json": &state, "batch.json": &batch} {
		if err := live.ReadJSON(filepath.Join(dir, name), target); err != nil {
			return nil, err
		}
	}
	if stopped.VictimIndex != 4 || stopped.ExitConfirmedAt.IsZero() || state.Round == nil ||
		stopped.PostExitHeight < state.Round.OpenHeight || stopped.PostExitHeight >= state.Round.CloseHeight {
		return nil, fmt.Errorf("missing fault timestamp or fault outside the committed admission window")
	}
	if err := live.AuditState(m, &state); err != nil {
		return nil, fmt.Errorf("independent application audit: %w", err)
	}
	if len(state.Registrations) != 1 || len(state.Services) != 1 || len(state.Results) != 2 ||
		len(state.Openings) != 2 || len(state.Orders) != 2 || len(state.Used) != 2 ||
		!state.Round.Registered || state.Active != nil || len(state.Queue) != 0 || len(state.Evidence) != 0 {
		return nil, fmt.Errorf("expected exactly two completed openings in one registration and one lock")
	}
	reg, lock := state.Registrations[0], state.Services[0]
	victim := m.Peers[stopped.VictimIndex].ID
	if reg.Round != state.Round.Number || reg.Height <= state.Round.CloseHeight ||
		reg.Height < stopped.PostExitHeight+2 || lock.Height <= reg.Height || lock.Height >= state.Height {
		return nil, fmt.Errorf("registration/lock heights inconsistent with the failure barrier")
	}
	listMembers := []string{}
	for _, list := range reg.Lists {
		if list.Node == victim {
			return nil, fmt.Errorf("exited validator in selected Common Registration lists")
		}
		listMembers = append(listMembers, list.Node)
	}
	if len(listMembers) != p.Quorum {
		return nil, fmt.Errorf("expected exactly four independently verified selected lists")
	}
	barriers, err := verifyBarriers(dir, m, &state, stopped)
	if err != nil {
		return nil, err
	}
	var ids []string
	promises := map[string][]string{}
	shares := map[string][]string{}
	listing := fmt.Sprintf("evm:%d:%s", batch.ChainID, batch.Contract.Hex())
	fixtures := []struct {
		owner      string
		quantity   int64
		submission int
	}{{"alice", 100_000, 2}, {"carol", 70_000, 1}}
	for i, fixture := range fixtures {
		owner := fixture.owner
		var receipt live.SubmissionReceipt
		if err := live.ReadJSON(filepath.Join(dir, fmt.Sprintf("submission-%d.json", fixture.submission)), &receipt); err != nil {
			return nil, err
		}
		count, err := live.VerifyReceipt(m, receipt)
		if err != nil {
			return nil, fmt.Errorf("verify %s admission receipt: %w", owner, err)
		}
		packet := receipt.Packet
		id := packet.ID()
		o := state.Openings[i].Order
		if count < p.Quorum || !receipt.Quorum || packet.Header.Round != reg.Round ||
			live.Hash(packet) != live.Hash(state.Orders[id]) || state.Used[packet.Ref()] != id ||
			state.Openings[i].ID != id || o.Owner != owner || o.Nonce != 0 || o.Kind != "buy" ||
			o.Quantity != fixture.quantity || o.Limit != 1 || !strings.EqualFold(o.Listing, listing) ||
			state.Results[i].Order != o.Ref() || state.Results[i].Status != "awaiting_evm" {
			return nil, fmt.Errorf("admission, opening or EVM handoff mismatch for %s", owner)
		}
		ids = append(ids, id)
		for _, promise := range receipt.Promises {
			promises[id] = append(promises[id], promise.Node)
		}
		seen := map[int]bool{}
		for _, share := range lock.Shares[id] {
			if share.Index < 0 || share.Index >= len(m.Peers) || share.Index == stopped.VictimIndex || seen[share.Index] {
				return nil, fmt.Errorf("unexpected, duplicate or exited share member for %s", id)
			}
			if err := threshold.VerifyDecryptionShare(m.Crypto, packet.Wrapped, share); err != nil {
				return nil, fmt.Errorf("verify share from %s for %s: %w", m.Peers[share.Index].ID, id, err)
			}
			seen[share.Index] = true
			shares[id] = append(shares[id], m.Peers[share.Index].ID)
		}
		if len(seen) < p.Threshold {
			return nil, fmt.Errorf("opening %s has only %d independent shares", id, len(seen))
		}
	}
	if !slices.Equal(ids, reg.Items) || !slices.Equal(ids, lock.Items) || len(lock.Shares) != len(ids) {
		return nil, fmt.Errorf("selected registration and consensus lock differ from the expected order")
	}
	replay, err := replayCommitted(dir, m, &state, stopped, barriers)
	if err != nil {
		return nil, err
	}
	for id, members := range shares {
		for _, node := range members {
			h := replay.ShareHeights[id][node]
			if h <= lock.Height || h > replay.RevealHeight {
				return nil, fmt.Errorf("share from %s for %s lacks a post-lock, pre-reveal commit", node, id)
			}
		}
	}
	evmSigners, err := verifyBatch(m, &state, batch, stopped.VictimIndex)
	if err != nil {
		return nil, err
	}
	return map[string]any{
		"status": "verified", "victim": victim, "exit_confirmed_at": stopped.ExitConfirmedAt,
		"post_exit_height": stopped.PostExitHeight, "registration_height": reg.Height,
		"registered_list_members": listMembers, "admission_members_by_order": promises,
		"lock_id": lock.ID, "lock_height": lock.Height, "ordered_ids": ids,
		"verified_share_members_by_order": shares, "verified_evm_members": evmSigners,
		"evm_digest": batch.Digest, "state_height": state.Height, "state_app_hash": live.Hash(&state),
		"consensus_replay": replay,
	}, nil
}

func main() {
	dir := flag.String("run-dir", "", "directory containing the archived run")
	flag.Parse()
	if *dir == "" {
		fmt.Fprintln(os.Stderr, "-run-dir is required")
		os.Exit(2)
	}
	evidence, err := verify(*dir)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	encoder := json.NewEncoder(os.Stdout)
	encoder.SetIndent("", "  ")
	if err := encoder.Encode(evidence); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
