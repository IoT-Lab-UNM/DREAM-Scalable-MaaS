package driver

import (
	"encoding/base64"
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestOperatingStateDoesNotClaimPhysicalCompletion(t *testing.T) {
	tests := []struct {
		name  string
		state RobotState
		fresh bool
		want  string
	}{
		{name: "stale", state: RobotState{Connected: true}, fresh: false, want: "OFFLINE"},
		{name: "disconnected", state: RobotState{}, fresh: true, want: "OFFLINE"},
		{name: "fault", state: RobotState{Connected: true, LastError: "tcp reset"}, fresh: true, want: "FAULT"},
		{name: "server queue", state: RobotState{Connected: true, QueueCount: 2}, fresh: true, want: "SERVER_QUEUE_NONEMPTY"},
		{name: "ready", state: RobotState{Connected: true}, fresh: true, want: "READY"},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			if got := operatingState(test.state, test.fresh); got != test.want {
				t.Fatalf("operatingState()=%q, want %q", got, test.want)
			}
		})
	}
}

func TestGetDeviceDataMapping(t *testing.T) {
	client, err := NewClient(ProtocolConfig{ConfigData: ConfigData{
		Adapter:  "robot-mqtt",
		SiteID:   "unm-lab",
		DeviceID: "freenove-arm-01",
	}})
	if err != nil {
		t.Fatal(err)
	}
	client.state = RobotState{
		Connected:         true,
		QueueCount:        0,
		LastServerMessage: "S12 K0",
		Timestamp:         "2026-08-20T00:50:58Z",
	}
	client.stateReceived = time.Now()
	client.lastAck = encodeTwinPayload([]byte(`{"command_id":"test-001","job_id":"manual-test","status":"sent"}`))

	tests := map[string]string{
		"availability":   "ONLINE",
		"operatingState": "READY",
		"currentTask":    "manual-test",
		"fault":          "NONE",
		"lastUpdate":     "2026-08-20T00:50:58Z",
	}
	for field, want := range tests {
		got, err := client.GetDeviceData(&VisitorConfig{VisitorConfigData: VisitorConfigData{
			Source: "robot-mqtt",
			Field:  field,
		}})
		if err != nil {
			t.Fatalf("field %s: %v", field, err)
		}
		if got != want {
			t.Fatalf("field %s=%q, want %q", field, got, want)
		}
	}
}

func TestTimestampIsKubeEdgeTwinSafe(t *testing.T) {
	got := normalizeTwinTimestamp("2026-08-20T03:09:13.698261+00:00")
	if got != "2026-08-20T03:09:13.698261Z" {
		t.Fatalf("normalizeTwinTimestamp()=%q", got)
	}
	if strings.Contains(got, "+") {
		t.Fatalf("normalized timestamp contains forbidden plus sign: %q", got)
	}
}

func TestTwinPayloadRoundTripUsesAllowedAlphabet(t *testing.T) {
	payload := []byte(`{"command_id":"test-001","job_id":"manual-test","action":"motor_enable","parameters":{}}`)
	encoded := encodeTwinPayload(payload)
	for _, char := range encoded {
		if !(char >= 'a' && char <= 'z') && !(char >= 'A' && char <= 'Z') &&
			!(char >= '0' && char <= '9') && !strings.ContainsRune("-_.,:/@#", char) {
			t.Fatalf("encoded twin contains forbidden character %q", char)
		}
	}
	decoded, err := decodeTwinPayload(encoded)
	if err != nil {
		t.Fatal(err)
	}
	if string(decoded) != string(payload) {
		t.Fatalf("decoded=%q, want %q", decoded, payload)
	}
}

func TestEncodedAckStillExposesCurrentTask(t *testing.T) {
	ack := []byte(`{"command_id":"test-001","job_id":"manual-test","status":"sent"}`)
	if got := jobIDFromAck(encodeTwinPayload(ack)); got != "manual-test" {
		t.Fatalf("jobIDFromAck()=%q", got)
	}
}

func TestEncodedRobotCommandShape(t *testing.T) {
	raw := `{"command_id":"test-001","job_id":"manual-test","action":"motor_enable","parameters":{}}`
	payload, err := decodeTwinPayload(twinPayloadPrefix + base64.RawURLEncoding.EncodeToString([]byte(raw)))
	if err != nil {
		t.Fatal(err)
	}
	var command RobotCommand
	if err := json.Unmarshal(payload, &command); err != nil {
		t.Fatal(err)
	}
	if command.Action != "motor_enable" || command.JobID != "manual-test" {
		t.Fatalf("unexpected command: %+v", command)
	}
}

func TestNewClientBuildsExistingAdapterTopics(t *testing.T) {
	client, err := NewClient(ProtocolConfig{ConfigData: ConfigData{
		Adapter:  "robot-mqtt",
		SiteID:   "unm-lab",
		DeviceID: "freenove-arm-01",
	}})
	if err != nil {
		t.Fatal(err)
	}
	prefix := "dream/v1/sites/unm-lab/devices/freenove-arm-01"
	if client.stateTopic != prefix+"/state" || client.ackTopic != prefix+"/acks" || client.cmdTopic != prefix+"/commands" {
		t.Fatalf("unexpected topics: state=%q ack=%q commands=%q", client.stateTopic, client.ackTopic, client.cmdTopic)
	}
}
