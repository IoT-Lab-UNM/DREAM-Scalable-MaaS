package driver

import (
	"encoding/json"
	"testing"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
)

// The fakes embed the real paho interfaces, so they satisfy every method the
// library declares (Wait, Done, AddRoute, Ack, ...); only the ones the driver
// actually calls are overridden. Calling any other method would panic, which
// would show up as a test failure rather than a silent pass.
type fakeToken struct{ mqtt.Token }

func (fakeToken) Wait() bool                     { return true }
func (fakeToken) WaitTimeout(time.Duration) bool { return true }
func (fakeToken) Error() error                   { return nil }

type fakeMQTT struct {
	mqtt.Client
	published [][]byte
}

func (f *fakeMQTT) Connect() mqtt.Token                                    { return fakeToken{} }
func (f *fakeMQTT) Subscribe(string, byte, mqtt.MessageHandler) mqtt.Token { return fakeToken{} }
func (f *fakeMQTT) IsConnected() bool                                      { return true }
func (f *fakeMQTT) Disconnect(uint)                                        {}
func (f *fakeMQTT) Publish(_ string, _ byte, _ bool, payload interface{}) mqtt.Token {
	f.published = append(f.published, payload.([]byte))
	return fakeToken{}
}

type fakeMsg struct {
	mqtt.Message
	payload []byte
}

func (m fakeMsg) Payload() []byte { return m.payload }

func fakeMessage(payload string) mqtt.Message { return fakeMsg{payload: []byte(payload)} }

func lifecycleClient(t *testing.T, variant string) (*CustomizedClient, *fakeMQTT) {
	t.Helper()
	t.Setenv("DREAM_VARIANT", variant)
	c, err := NewClient(ProtocolConfig{ConfigData: ConfigData{Adapter: "robot-mqtt", SiteID: "s", DeviceID: "d"}})
	if err != nil {
		t.Fatal(err)
	}
	fake := &fakeMQTT{}
	c.mqttClient = fake
	return c, fake
}

func slotStatus(t *testing.T, c *CustomizedClient) string {
	t.Helper()
	if c.lastAck == "NONE" {
		return "NONE"
	}
	raw, err := decodeTwinPayload(c.lastAck)
	if err != nil {
		t.Fatal(err)
	}
	var body map[string]interface{}
	_ = json.Unmarshal(raw, &body)
	s, _ := body["status"].(string)
	return s
}

func TestLifecycleFieldsReachAdapter(t *testing.T) {
	c, fake := lifecycleClient(t, "full")
	cmd := `{"command_id":"c1","job_id":"j","action":"sensor_home","basis_version":"2026-11-20T12:00:00Z","expires_at":"2026-11-20T12:01:00Z"}`
	if err := c.SetDeviceData(encodeTwinPayload([]byte(cmd)), &VisitorConfig{VisitorConfigData: VisitorConfigData{Field: "requestedAction"}}); err != nil {
		t.Fatal(err)
	}
	var sent map[string]interface{}
	_ = json.Unmarshal(fake.published[0], &sent)
	if sent["expires_at"] != "2026-11-20T12:01:00Z" || sent["basis_version"] != "2026-11-20T12:00:00Z" {
		t.Fatalf("lifecycle fields dropped: %v", sent)
	}
}

func TestIntermediateAcksDoNotOverwriteSlot(t *testing.T) {
	c, _ := lifecycleClient(t, "full")
	c.onAck(nil, fakeMessage(`{"command_id":"c1","status":"succeeded","terminal":true}`))
	select {
	case <-c.AckNotify:
	default:
		t.Fatal("terminal ack did not signal a push")
	}
	c.onAck(nil, fakeMessage(`{"command_id":"c2","status":"sent","terminal":false}`))
	if got := slotStatus(t, c); got != "succeeded" {
		t.Fatalf("intermediate ack overwrote the slot: %s", got)
	}
	c.onAck(nil, fakeMessage(`{"command_id":"c2","status":"unknown","terminal":true}`))
	if got := slotStatus(t, c); got != "unknown" {
		t.Fatalf("terminal ack not recorded: %s", got)
	}
}

func TestB0KeepsEveryAck(t *testing.T) {
	c, _ := lifecycleClient(t, "b0")
	c.onAck(nil, fakeMessage(`{"command_id":"c1","status":"sent"}`))
	if got := slotStatus(t, c); got != "sent" {
		t.Fatalf("b0 behaviour changed: %s", got)
	}
	select {
	case <-c.AckNotify:
		t.Fatal("b0 must not push early")
	default:
	}
}

func TestCurrentTaskClearsAfterTerminalAck(t *testing.T) {
	c, _ := lifecycleClient(t, "full")
	vis := &VisitorConfig{VisitorConfigData: VisitorConfigData{Source: "robot-mqtt", Field: "currentTask"}}
	c.onAck(nil, fakeMessage(`{"command_id":"c1","job_id":"j1","status":"sent","terminal":false}`))
	if got, _ := c.GetDeviceData(vis); got != "j1" {
		t.Fatalf("while executing currentTask=%v, want j1", got)
	}
	c.onAck(nil, fakeMessage(`{"command_id":"c1","job_id":"j1","status":"succeeded","terminal":true}`))
	if got, _ := c.GetDeviceData(vis); got != "NONE" {
		t.Fatalf("after terminal ack currentTask=%v, want NONE", got)
	}
	c.onAck(nil, fakeMessage(`{"command_id":"c2","job_id":"j2","status":"rejected","terminal":true}`))
	if got, _ := c.GetDeviceData(vis); got != "NONE" {
		t.Fatalf("rejected without execution currentTask=%v, want NONE", got)
	}
}

func TestTerminalAckFitsTwinLimit(t *testing.T) {
	c, _ := lifecycleClient(t, "full")
	long := `{"command_id":"job-4e49a2ee-ecf5-41db-945b-aea8c015a1e6","job_id":"4e49a2ee-ecf5-41db-945b-aea8c015a1e6",` +
		`"device_id":"freenove-arm-01","device_type":"freenove-arm","gateway":"robotarm","site_id":"unm-lab",` +
		`"schema_version":"1.0","timestamp":"2026-11-17T22:59:58.125230+00:00","status":"succeeded","terminal":true,` +
		`"variant":"full","evidence":"barrier_queue_drained","execution_seconds":13.773,` +
		`"freenove_command":"G0 X0.0 Y200.0 Z45.0","barrier":"G4 T1","completion_semantics":"barrier_queue_drain"}`
	c.onAck(nil, fakeMessage(long))
	vis := &VisitorConfig{VisitorConfigData: VisitorConfigData{Source: "robot-mqtt", Field: "commandAck"}}
	got, _ := c.GetDeviceData(vis)
	raw := got.(string)
	if len(raw) > maxTwinValueLength {
		t.Fatalf("commandAck is %d bytes, limit %d", len(raw), maxTwinValueLength)
	}
	payload, err := decodeTwinPayload(raw)
	if err != nil {
		t.Fatal(err)
	}
	var ack map[string]interface{}
	if err := json.Unmarshal(payload, &ack); err != nil {
		t.Fatal(err)
	}
	if ack["status"] != "succeeded" || ack["command_id"] != "job-4e49a2ee-ecf5-41db-945b-aea8c015a1e6" ||
		ack["job_id"] != "4e49a2ee-ecf5-41db-945b-aea8c015a1e6" || ack["evidence"] != "barrier_queue_drained" {
		t.Fatalf("compacted ack lost a needed field: %v", ack)
	}
}
