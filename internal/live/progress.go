package live

import (
	"net/http"
	"strconv"
)

// progress returns public references from committed state. Observers need not
// repeatedly copy or download every encrypted packet and decryption share.
func (n *liveNode) progress(w http.ResponseWriter, r *http.Request) {
	if !method(w, r, http.MethodGet) {
		return
	}
	after := 0
	if raw := r.URL.Query().Get("after"); raw != "" {
		var err error
		after, err = strconv.Atoi(raw)
		if err != nil || after < 0 {
			http.Error(w, "invalid batch cursor", http.StatusBadRequest)
			return
		}
	}
	info := n.committedProgress(after, r.URL.Query().Has("round_only"))
	sendJSON(w, http.StatusOK, info)
}

func (n *liveNode) committedProgress(after int, roundOnly bool) map[string]any {
	n.machine.mu.RLock()
	defer n.machine.mu.RUnlock()
	s := n.machine.state
	out := map[string]any{"height": s.Height, "queue_length": len(s.Queue)}
	if r := s.Round; r != nil {
		out["round"] = map[string]any{"number": r.Number, "close_height": r.CloseHeight, "registered": r.Registered}
	}
	if roundOnly {
		return out
	}
	locks := make([]map[string]any, 0)
	add := func(l *Lock) {
		if l.Number <= after {
			return
		}
		owners := make([]string, 0, len(l.Items))
		for _, id := range l.Items {
			owners = append(owners, s.Orders[id].Header.Owner)
		}
		locks = append(locks, map[string]any{"number": l.Number, "height": l.Height, "lock_id": l.ID, "packets": l.Items, "owners": owners})
	}
	for i := min(after, len(s.Services)); i < len(s.Services); i++ {
		add(&s.Services[i])
	}
	if s.Active != nil {
		add(s.Active)
	}
	out["locks"] = locks
	out["completed"] = len(s.Services)
	if !n.cfg.Manifest.Policy.DirectBatch {
		registered := make(map[string]string, len(s.Used))
		for ref, id := range s.Used {
			registered[ref] = id
		}
		out["registered"] = registered
	}
	return out
}
