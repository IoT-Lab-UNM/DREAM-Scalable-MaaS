package driver

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestTwinPayloadUsesAllowedAlphabet(t *testing.T) {
	payload := []byte(`{"command_id":"printer-1","action":"status_refresh","parameters":{}}`)
	encoded := encodeTwinPayload(payload)
	if len(encoded) > maxTwinValueLength {
		t.Fatalf("encoded payload too long: %d", len(encoded))
	}
	for _, char := range encoded {
		if !(char >= 'a' && char <= 'z') && !(char >= 'A' && char <= 'Z') &&
			!(char >= '0' && char <= '9') && !strings.ContainsRune("-_.,:/@#", char) {
			t.Fatalf("encoded twin contains forbidden character %q", char)
		}
	}
	decoded, err := decodeTwinPayload(encoded)
	if err != nil || string(decoded) != string(payload) {
		t.Fatalf("round trip failed: decoded=%q err=%v", decoded, err)
	}
}

func TestSafeTwinScalarEncodesSpaces(t *testing.T) {
	if got := safeTwinScalar("Print from SD"); !strings.HasPrefix(got, twinPayloadPrefix) {
		t.Fatalf("unsafe scalar was not encoded: %q", got)
	}
	if got := safeTwinScalar("Operational"); got != "Operational" {
		t.Fatalf("safe scalar changed: %q", got)
	}
}

func TestRefreshMapsOctoPrintState(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
		if request.Header.Get("X-Api-Key") != "test-key" {
			http.Error(writer, "forbidden", http.StatusForbidden)
			return
		}
		writer.Header().Set("Content-Type", "application/json")
		switch request.URL.Path {
		case "/api/connection":
			_, _ = writer.Write([]byte(`{"current":{"state":"Operational"}}`))
		case "/api/job":
			_, _ = writer.Write([]byte(`{"job":{"file":{"name":"cube.gcode"}},"progress":{"completion":12.5}}`))
		case "/api/printer":
			_, _ = writer.Write([]byte(`{"state":{"text":"Operational","error":""},"temperature":{"tool0":{"actual":21.8},"bed":{"actual":21.87}}}`))
		default:
			http.NotFound(writer, request)
		}
	}))
	defer server.Close()

	client, err := NewClient(ProtocolConfig{ConfigData: ConfigData{
		Adapter:      "octoprint-rest",
		OctoPrintURL: server.URL,
	}})
	if err != nil {
		t.Fatal(err)
	}
	client.apiKey = "test-key"
	client.httpClient = server.Client()
	if err := client.refresh(true); err != nil {
		t.Fatal(err)
	}
	if client.snapshot.PrinterState != "Operational" || client.snapshot.ActiveJob != "cube.gcode" {
		t.Fatalf("unexpected snapshot: %+v", client.snapshot)
	}
	if formatNumber(client.snapshot.Progress) != "12.50" || formatNumber(client.snapshot.NozzleTemperature) != "21.80" {
		t.Fatalf("unexpected metrics: %+v", client.snapshot)
	}
}

func TestStartFileRequiresExplicitPhysicalConfirmation(t *testing.T) {
	client, err := NewClient(ProtocolConfig{ConfigData: ConfigData{Adapter: "octoprint-rest"}})
	if err != nil {
		t.Fatal(err)
	}
	err = client.executeCommand(PrinterCommand{
		Action:     "start_file",
		Parameters: map[string]interface{}{"path": "cube.gcode"},
	})
	if err == nil || !strings.Contains(err.Error(), "confirmPhysicalStart") {
		t.Fatalf("unsafe start was not rejected: %v", err)
	}
}

func TestPersistentDeduplicationReturnsPriorAck(t *testing.T) {
	directory := t.TempDir()
	statePath := filepath.Join(directory, "commands.json")
	client, err := NewClient(ProtocolConfig{ConfigData: ConfigData{
		Adapter:          "octoprint-rest",
		CommandStatePath: statePath,
	}})
	if err != nil {
		t.Fatal(err)
	}
	ack := encodeTwinPayload([]byte(`{"command_id":"once","status":"succeeded"}`))
	if err := client.recordCommand("once", ack); err != nil {
		t.Fatal(err)
	}

	restarted, err := NewClient(ProtocolConfig{ConfigData: ConfigData{
		Adapter:          "octoprint-rest",
		CommandStatePath: statePath,
	}})
	if err != nil {
		t.Fatal(err)
	}
	if err := restarted.loadCommandState(); err != nil {
		t.Fatal(err)
	}
	if restarted.processed["once"] != ack {
		t.Fatalf("persisted acknowledgment was not restored")
	}
	if info, err := os.Stat(statePath); err != nil || info.Mode().Perm() != 0600 {
		t.Fatalf("unexpected state-file permissions: info=%v err=%v", info, err)
	}
}

func TestAckIsValidJSONAfterDecode(t *testing.T) {
	client, _ := NewClient(ProtocolConfig{ConfigData: ConfigData{Adapter: "octoprint-rest"}})
	encoded := client.makeAck(PrinterCommand{CommandID: "c1", JobID: "j1", Action: "status_refresh"}, "succeeded", "")
	payload, err := decodeTwinPayload(encoded)
	if err != nil {
		t.Fatal(err)
	}
	var decoded map[string]interface{}
	if err := json.Unmarshal(payload, &decoded); err != nil {
		t.Fatal(err)
	}
	if decoded["status"] != "succeeded" {
		t.Fatalf("unexpected ack: %v", decoded)
	}
}
