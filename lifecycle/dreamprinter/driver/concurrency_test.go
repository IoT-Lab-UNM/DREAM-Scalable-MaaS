package driver

import (
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// slowOctoPrint answers like OctoPrint, takes postDelay to accept a file
// command, and reports the started file as the active job afterwards, so a
// second print start can only be refused if the edge serializes commands.
type slowOctoPrint struct {
	mu        sync.Mutex
	activeJob string
	posts     int32
	postDelay time.Duration
}

func (f *slowOctoPrint) server() *httptest.Server {
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		f.mu.Lock()
		job := f.activeJob
		f.mu.Unlock()
		switch {
		case r.URL.Path == "/api/connection":
			_, _ = w.Write([]byte(`{"current":{"state":"Operational"}}`))
		case r.URL.Path == "/api/job":
			_, _ = w.Write([]byte(`{"job":{"file":{"name":"` + job + `"}},"progress":{"completion":5}}`))
		case r.URL.Path == "/api/printer":
			state := "Operational"
			if job != "" {
				state = "Printing"
			}
			_, _ = w.Write([]byte(`{"state":{"text":"` + state + `","error":""},"temperature":{"tool0":{"actual":21},"bed":{"actual":21}}}`))
		case strings.HasPrefix(r.URL.Path, "/api/files/local/") && r.Method == http.MethodPost:
			atomic.AddInt32(&f.posts, 1)
			time.Sleep(f.postDelay)
			f.mu.Lock()
			f.activeJob = strings.TrimPrefix(r.URL.Path, "/api/files/local/")
			f.mu.Unlock()
			w.WriteHeader(http.StatusNoContent)
		default:
			http.NotFound(w, r)
		}
	}))
}

func fire(t *testing.T, c *CustomizedClient, cmds []map[string]interface{}) {
	t.Helper()
	var start, done sync.WaitGroup
	start.Add(1)
	for _, cmd := range cmds {
		done.Add(1)
		raw := twinCommand(t, cmd)
		go func() {
			defer done.Done()
			start.Wait()
			_ = c.SetDeviceData(raw, requested)
		}()
	}
	start.Done()
	done.Wait()
}

// S2 under A4: concurrent deliveries of one identifier start one action.
func TestConcurrentSameIdentifierActsOnce(t *testing.T) {
	fake := &slowOctoPrint{postDelay: 100 * time.Millisecond}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	cmds := make([]map[string]interface{}, 8)
	for i := range cmds {
		cmds[i] = printCmd("same", nil)
	}
	fire(t, c, cmds)
	if n := atomic.LoadInt32(&fake.posts); n != 1 {
		t.Fatalf("8 concurrent deliveries of one command_id reached OctoPrint %d times, want 1", n)
	}
}

// S3: two lifecycle commands cannot both pass the precondition before either acts.
func TestConcurrentDifferentPrintStartsSerialized(t *testing.T) {
	fake := &slowOctoPrint{postDelay: 100 * time.Millisecond}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	cmds := make([]map[string]interface{}, 8)
	for i := range cmds {
		cmds[i] = printCmd("p"+string(rune('a'+i)), nil)
	}
	fire(t, c, cmds)
	if n := atomic.LoadInt32(&fake.posts); n != 1 {
		t.Fatalf("8 concurrent print starts reached OctoPrint %d times, want 1", n)
	}
	rejected := 0
	for i := range cmds {
		if strings.Contains(c.processed["p"+string(rune('a'+i))], "") && ackStatus(c.processed["p"+string(rune('a'+i))]) == "rejected" {
			rejected++
		}
	}
	if rejected != 7 {
		t.Fatalf("rejected %d of 7 concurrent print starts, want 7", rejected)
	}
}

// KubeEdge can run two clients of one device in a process (re-initialization
// while a handler is still running): the lock and the journal are per device.
func TestConcurrentSameIdentifierAcrossClientsActsOnce(t *testing.T) {
	fake := &slowOctoPrint{postDelay: 50 * time.Millisecond}
	srv := fake.server()
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "c.json")
	a := newLifecycleClient(t, VariantFull, path, srv.URL, srv.Client())
	b := newLifecycleClient(t, VariantFull, path, srv.URL, srv.Client())
	raw := twinCommand(t, printCmd("shared", nil))
	var start, done sync.WaitGroup
	start.Add(1)
	for i := 0; i < 8; i++ {
		client := a
		if i%2 == 1 {
			client = b
		}
		done.Add(1)
		go func() {
			defer done.Done()
			start.Wait()
			_ = client.SetDeviceData(raw, requested)
		}()
	}
	start.Done()
	done.Wait()
	if n := atomic.LoadInt32(&fake.posts); n != 1 {
		t.Fatalf("deliveries split across two clients reached OctoPrint %d times, want 1", n)
	}
	// A later delivery to either client replays the outcome without acting.
	_ = b.SetDeviceData(raw, requested)
	if n := atomic.LoadInt32(&fake.posts); n != 1 {
		t.Fatalf("redelivery acted again, posts=%d", n)
	}
}
