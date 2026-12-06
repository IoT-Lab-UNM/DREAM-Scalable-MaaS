package driver

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// fakeOctoPrint serves the three read endpoints and counts file POSTs.
type fakeOctoPrint struct {
	activeJob string
	posts     int32
	postCode  int
}

func (f *fakeOctoPrint) server() *httptest.Server {
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.URL.Path == "/api/connection":
			_, _ = w.Write([]byte(`{"current":{"state":"Operational"}}`))
		case r.URL.Path == "/api/job":
			_, _ = w.Write([]byte(`{"job":{"file":{"name":"` + f.activeJob + `"}},"progress":{"completion":5}}`))
		case r.URL.Path == "/api/printer":
			state := "Operational"
			if f.activeJob != "" {
				state = "Printing"
			}
			_, _ = w.Write([]byte(`{"state":{"text":"` + state + `","error":""},"temperature":{"tool0":{"actual":21},"bed":{"actual":21}}}`))
		case strings.HasPrefix(r.URL.Path, "/api/files/local/") && r.Method == http.MethodPost:
			atomic.AddInt32(&f.posts, 1)
			if f.postCode != 0 {
				w.WriteHeader(f.postCode)
				return
			}
			w.WriteHeader(http.StatusNoContent)
		default:
			http.NotFound(w, r)
		}
	}))
}

func newLifecycleClient(t *testing.T, variant, statePath, url string, httpClient *http.Client) *CustomizedClient {
	t.Helper()
	t.Setenv("DREAM_VARIANT", variant)
	client, err := NewClient(ProtocolConfig{ConfigData: ConfigData{
		Adapter: "octoprint-rest", OctoPrintURL: url, CommandStatePath: statePath,
	}})
	if err != nil {
		t.Fatal(err)
	}
	client.apiKey = "k"
	client.httpClient = httpClient
	client.now = func() time.Time { return time.Date(2026, 11, 20, 12, 0, 0, 0, time.UTC) }
	return client
}

func twinCommand(t *testing.T, fields map[string]interface{}) string {
	t.Helper()
	payload, _ := json.Marshal(fields)
	return encodeTwinPayload(payload)
}

func lastStatus(c *CustomizedClient) (string, map[string]interface{}) {
	decoded, _ := decodeTwinPayload(c.lastAck)
	var body map[string]interface{}
	_ = json.Unmarshal(decoded, &body)
	status, _ := body["status"].(string)
	return status, body
}

var requested = &VisitorConfig{VisitorConfigData: VisitorConfigData{Field: "requestedAction"}}

func printCmd(id string, extra map[string]interface{}) map[string]interface{} {
	cmd := map[string]interface{}{
		"command_id": id, "job_id": "j-" + id, "action": "print_file",
		"parameters": map[string]interface{}{"path": "cube.gcode", "confirmPhysicalStart": true},
	}
	for k, v := range extra {
		cmd[k] = v
	}
	return cmd
}

func TestFullPrintSucceedsAndSignalsPush(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	if err := c.SetDeviceData(twinCommand(t, printCmd("p1", nil)), requested); err != nil {
		t.Fatal(err)
	}
	if status, body := lastStatus(c); status != "succeeded" || body["terminal"] != true {
		t.Fatalf("got %s %v", status, body)
	}
	select {
	case <-c.AckNotify:
	default:
		t.Fatal("terminal ack did not signal an immediate push")
	}
}

func TestExpiredCommandNeverTouchesPrinter(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	cmd := printCmd("p2", map[string]interface{}{"expires_at": "2026-11-20T11:59:00Z"})
	_ = c.SetDeviceData(twinCommand(t, cmd), requested)
	if status, _ := lastStatus(c); status != "expired" || fake.posts != 0 {
		t.Fatalf("status=%s posts=%d", status, fake.posts)
	}
}

func TestBusyPrinterRejectedByPrecondition(t *testing.T) {
	fake := &fakeOctoPrint{activeJob: "other.gcode"}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	_ = c.SetDeviceData(twinCommand(t, printCmd("p3", nil)), requested)
	status, body := lastStatus(c)
	if status != "rejected" || !strings.Contains(body["reason"].(string), "precondition") || fake.posts != 0 {
		t.Fatalf("status=%s body=%v posts=%d", status, body, fake.posts)
	}
}

func TestNoExpiryVariantSkipsChecks(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantNoExpiry, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	_ = c.SetDeviceData(twinCommand(t, printCmd("p4", map[string]interface{}{"expires_at": "2026-11-20T11:00:00Z"})), requested)
	if fake.posts != 1 {
		t.Fatalf("ablation should execute the expired command, posts=%d", fake.posts)
	}
}

func TestDuplicateDoesNotActTwice(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	raw := twinCommand(t, printCmd("p5", nil))
	_ = c.SetDeviceData(raw, requested)
	_ = c.SetDeviceData(raw, requested)
	if fake.posts != 1 {
		t.Fatalf("duplicate executed: posts=%d", fake.posts)
	}
	if status, _ := lastStatus(c); status != "succeeded" {
		t.Fatalf("duplicate hid the first outcome: %s", status)
	}
}

func TestNoIdemVariantExecutesDuplicate(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	dir := t.TempDir()
	c := newLifecycleClient(t, VariantNoIdem, filepath.Join(dir, "c.json"), srv.URL, srv.Client())
	raw := twinCommand(t, printCmd("p6", nil))
	_ = c.SetDeviceData(raw, requested)
	_ = c.SetDeviceData(raw, requested)
	if fake.posts != 2 {
		t.Fatalf("ablation should re-execute, posts=%d", fake.posts)
	}
	logged, err := os.ReadFile(filepath.Join(dir, "actions.jsonl"))
	if err != nil || strings.Count(string(logged), `"command_id":"p6"`) != 2 {
		t.Fatalf("action log should hold both executions: %q err=%v", logged, err)
	}
}

func TestRestartDuringExecutionBecomesUnknown(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "c.json")
	c := newLifecycleClient(t, VariantFull, path, srv.URL, srv.Client())
	cmd := PrinterCommand{CommandID: "p7", JobID: "j", Action: "print_file"}
	if err := c.recordCommand("p7", c.makeLifecycleAck(cmd, "executing", "", "")); err != nil {
		t.Fatal(err)
	}
	restarted := newLifecycleClient(t, VariantFull, path, srv.URL, srv.Client())
	if err := restarted.loadCommandState(); err != nil {
		t.Fatal(err)
	}
	if err := restarted.recoverAfterRestart(); err != nil {
		t.Fatal(err)
	}
	if status, _ := lastStatus(restarted); status != "unknown" {
		t.Fatalf("got %s", status)
	}
	_ = restarted.SetDeviceData(twinCommand(t, printCmd("p7", nil)), requested)
	if fake.posts != 0 {
		t.Fatal("a command of unknown outcome was executed again")
	}
}

func TestIntermediateStateNeverOverwritesSlot(t *testing.T) {
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), "http://127.0.0.1:1", http.DefaultClient)
	done := c.makeLifecycleAck(PrinterCommand{CommandID: "a"}, "succeeded", "", "x")
	_ = c.recordCommand("a", done)
	_ = c.recordCommand("b", c.makeLifecycleAck(PrinterCommand{CommandID: "b"}, "executing", "", ""))
	if c.lastAck != done {
		t.Fatal("executing state overwrote a terminal ack")
	}
}

func TestOctoPrintRefusalIsFailed(t *testing.T) {
	fake := &fakeOctoPrint{postCode: http.StatusConflict}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	_ = c.SetDeviceData(twinCommand(t, printCmd("p8", nil)), requested)
	if status, _ := lastStatus(c); status != "failed" {
		t.Fatalf("got %s", status)
	}
}

func TestMissingConfirmationIsRejected(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	c := newLifecycleClient(t, VariantFull, filepath.Join(t.TempDir(), "c.json"), srv.URL, srv.Client())
	cmd := printCmd("p9", nil)
	cmd["parameters"] = map[string]interface{}{"path": "cube.gcode"}
	_ = c.SetDeviceData(twinCommand(t, cmd), requested)
	if status, _ := lastStatus(c); status != "rejected" || fake.posts != 0 {
		t.Fatalf("got %s posts=%d", status, fake.posts)
	}
}

func TestReinitInSameProcessDoesNotMarkUnknown(t *testing.T) {
	fake := &fakeOctoPrint{}
	srv := fake.server()
	defer srv.Close()
	t.Setenv("OCTOPRINT_API_KEY", "k")
	path := filepath.Join(t.TempDir(), "c.json")

	first := newLifecycleClient(t, VariantFull, path, srv.URL, srv.Client())
	if err := first.InitDevice(); err != nil { // process start: recovery runs
		t.Fatal(err)
	}
	cmd := PrinterCommand{CommandID: "p8", JobID: "j", Action: "print_file"}
	if err := first.recordCommand("p8", first.makeLifecycleAck(cmd, "executing", "", "")); err != nil {
		t.Fatal(err)
	}
	// KubeEdge re-initializes the device after a Device update, same process.
	again := newLifecycleClient(t, VariantFull, path, srv.URL, srv.Client())
	if err := again.InitDevice(); err != nil {
		t.Fatal(err)
	}
	if status, _ := lastStatus(again); status == "unknown" {
		t.Fatal("re-initialization inside the same process marked an executing command unknown")
	}
}
