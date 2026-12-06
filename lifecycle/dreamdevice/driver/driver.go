package driver

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
	"k8s.io/klog/v2"

	"github.com/kubeedge/mapper-framework/pkg/common"
)

const (
	defaultMQTTHost          = "127.0.0.1"
	defaultMQTTPort          = 1883
	defaultStaleAfterSeconds = 15
)

func NewClient(protocol ProtocolConfig) (*CustomizedClient, error) {
	cfg := protocol.ConfigData
	if strings.TrimSpace(cfg.Adapter) != "robot-mqtt" {
		return nil, fmt.Errorf("unsupported DREAM adapter %q on robot mapper", cfg.Adapter)
	}
	if cfg.MQTTHost == "" {
		cfg.MQTTHost = defaultMQTTHost
	}
	if cfg.MQTTPort == 0 {
		cfg.MQTTPort = defaultMQTTPort
	}
	if cfg.SiteID == "" || cfg.DeviceID == "" {
		return nil, errors.New("siteID and deviceID are required in protocol configData")
	}
	if cfg.StaleAfterSeconds <= 0 {
		cfg.StaleAfterSeconds = defaultStaleAfterSeconds
	}

	prefix := fmt.Sprintf("dream/v1/sites/%s/devices/%s", cfg.SiteID, cfg.DeviceID)
	if cfg.StateTopic == "" {
		cfg.StateTopic = prefix + "/state"
	}
	if cfg.AckTopic == "" {
		cfg.AckTopic = prefix + "/acks"
	}
	if cfg.CommandTopic == "" {
		cfg.CommandTopic = prefix + "/commands"
	}
	protocol.ConfigData = cfg

	return &CustomizedClient{
		ProtocolConfig: protocol,
		deviceMutex:    sync.RWMutex{},
		stateTopic:     cfg.StateTopic,
		ackTopic:       cfg.AckTopic,
		cmdTopic:       cfg.CommandTopic,
		lastAck:        "NONE",
		lastCommand:    "NONE",
		variant:        variantFromEnv(),
		AckNotify:      make(chan struct{}, 1),
	}, nil
}

func (c *CustomizedClient) InitDevice() error {
	broker := fmt.Sprintf("tcp://%s:%d", c.MQTTHost, c.MQTTPort)
	opts := mqtt.NewClientOptions().
		AddBroker(broker).
		SetClientID("dream-device-mapper-" + c.DeviceID).
		SetCleanSession(true).
		SetAutoReconnect(true).
		SetConnectTimeout(5 * time.Second).
		SetKeepAlive(30 * time.Second).
		SetOrderMatters(true)
	opts.SetOnConnectHandler(func(client mqtt.Client) {
		if err := c.subscribe(client); err != nil {
			klog.Errorf("DREAM MQTT resubscribe failed: %v", err)
		}
	})
	opts.SetConnectionLostHandler(func(_ mqtt.Client, err error) {
		klog.Errorf("DREAM MQTT connection lost: %v", err)
	})

	c.mqttClient = mqtt.NewClient(opts)
	token := c.mqttClient.Connect()
	if !token.WaitTimeout(8 * time.Second) {
		return fmt.Errorf("timeout connecting to MQTT broker %s", broker)
	}
	if token.Error() != nil {
		return fmt.Errorf("connect to MQTT broker %s: %w", broker, token.Error())
	}
	return nil
}

func (c *CustomizedClient) subscribe(client mqtt.Client) error {
	stateToken := client.Subscribe(c.stateTopic, 1, c.onState)
	if !stateToken.WaitTimeout(5 * time.Second) {
		return fmt.Errorf("timeout subscribing to %s", c.stateTopic)
	}
	if stateToken.Error() != nil {
		return fmt.Errorf("subscribe to %s: %w", c.stateTopic, stateToken.Error())
	}
	ackToken := client.Subscribe(c.ackTopic, 1, c.onAck)
	if !ackToken.WaitTimeout(5 * time.Second) {
		return fmt.Errorf("timeout subscribing to %s", c.ackTopic)
	}
	if ackToken.Error() != nil {
		return fmt.Errorf("subscribe to %s: %w", c.ackTopic, ackToken.Error())
	}
	klog.Infof("DREAM mapper subscribed to %s and %s", c.stateTopic, c.ackTopic)
	return nil
}

func (c *CustomizedClient) onState(_ mqtt.Client, message mqtt.Message) {
	var state RobotState
	if err := json.Unmarshal(message.Payload(), &state); err != nil {
		klog.Errorf("invalid robot state payload: %v", err)
		return
	}
	c.deviceMutex.Lock()
	c.state = state
	c.stateReceived = time.Now()
	c.deviceMutex.Unlock()
}

func (c *CustomizedClient) onAck(_ mqtt.Client, message mqtt.Message) {
	var ack map[string]interface{}
	if err := json.Unmarshal(message.Payload(), &ack); err != nil {
		klog.Errorf("invalid robot acknowledgment payload: %v", err)
		return
	}
	compact, err := json.Marshal(ack)
	if err != nil {
		klog.Errorf("cannot normalize robot acknowledgment: %v", err)
		return
	}
	if c.variant != "b0" {
		// The adapter's full ack (site, gateway, schema, wire command, ...) encodes to
		// more than KubeEdge's 512-byte twin limit once IDs are UUIDs, and CloudCore then
		// drops the write silently. Keep only the fields the Job Manager and the analysis use.
		compact = compactRobotAck(ack)
		// M6 slot semantics: only terminal outcomes reach commandAck, so
		// received/executing/sent can no longer overwrite a result.
		jobID, _ := ack["job_id"].(string)
		if terminal, _ := ack["terminal"].(bool); !terminal {
			klog.V(3).Infof("DREAM intermediate robot ack %v for %v", ack["status"], ack["command_id"])
			if status, _ := ack["status"].(string); status == "sent" || status == "executing" {
				c.deviceMutex.Lock()
				c.activeJob = strings.TrimSpace(jobID)
				c.deviceMutex.Unlock()
			}
			return
		}
		c.deviceMutex.Lock()
		if c.activeJob == strings.TrimSpace(jobID) || jobID == "" {
			c.activeJob = ""
		}
		c.deviceMutex.Unlock()
	}
	c.deviceMutex.Lock()
	c.lastAck = encodeTwinPayload(compact)
	c.deviceMutex.Unlock()
	if c.variant != "b0" {
		select {
		case c.AckNotify <- struct{}{}:
		default:
		}
	}
}

func variantFromEnv() string {
	switch v := strings.ToLower(strings.TrimSpace(os.Getenv("DREAM_VARIANT"))); v {
	case "full", "no_expiry", "no_idem":
		return v
	default:
		return "b0"
	}
}

func (c *CustomizedClient) GetDeviceData(visitor *VisitorConfig) (interface{}, error) {
	if strings.TrimSpace(visitor.Source) != "robot-mqtt" {
		return nil, fmt.Errorf("unsupported visitor source %q", visitor.Source)
	}

	c.deviceMutex.RLock()
	state := c.state
	received := c.stateReceived
	lastAck := c.lastAck
	lastCommand := c.lastCommand
	activeJob := c.activeJob
	c.deviceMutex.RUnlock()

	fresh := !received.IsZero() && time.Since(received) <= time.Duration(c.StaleAfterSeconds)*time.Second
	switch strings.TrimSpace(visitor.Field) {
	case "availability":
		if fresh && state.Connected {
			return "ONLINE", nil
		}
		return "OFFLINE", nil
	case "operatingState":
		return operatingState(state, fresh), nil
	case "currentTask":
		if c.variant == "b0" {
			return jobIDFromAck(lastAck), nil
		}
		if activeJob == "" {
			return "NONE", nil
		}
		return activeJob, nil
	case "commandAck":
		return lastAck, nil
	case "fault":
		return faultString(state.LastError), nil
	case "requestedAction":
		return lastCommand, nil
	case "lastUpdate":
		if state.Timestamp != "" {
			return normalizeTwinTimestamp(state.Timestamp), nil
		}
		if !received.IsZero() {
			return received.UTC().Format(time.RFC3339Nano), nil
		}
		return "NEVER", nil
	default:
		return nil, fmt.Errorf("unsupported robot twin field %q", visitor.Field)
	}
}

func operatingState(state RobotState, fresh bool) string {
	if !fresh || !state.Connected {
		return "OFFLINE"
	}
	if faultString(state.LastError) != "NONE" {
		return "FAULT"
	}
	// Queue depth is server-side only; it is not proof of physical completion.
	if state.QueueCount > 0 {
		return "SERVER_QUEUE_NONEMPTY"
	}
	return "READY"
}

func faultString(value interface{}) string {
	if value == nil {
		return "NONE"
	}
	if text, ok := value.(string); ok {
		text = strings.TrimSpace(text)
		if text == "" || strings.EqualFold(text, "null") {
			return "NONE"
		}
		return encodeTwinPayload([]byte(text))
	}
	encoded, err := json.Marshal(value)
	if err != nil || string(encoded) == "null" || string(encoded) == "{}" {
		return "NONE"
	}
	return encodeTwinPayload(encoded)
}

func jobIDFromAck(raw string) string {
	if raw == "" || raw == "NONE" {
		return "NONE"
	}
	payload, err := decodeTwinPayload(raw)
	if err != nil {
		return "NONE"
	}
	var ack struct {
		JobID string `json:"job_id"`
	}
	if err := json.Unmarshal(payload, &ack); err != nil || strings.TrimSpace(ack.JobID) == "" {
		return "NONE"
	}
	return ack.JobID
}

const twinPayloadPrefix = "b64url:"

// KubeEdge v1.23 twin STRING values accept only [a-zA-Z0-9-_.,:/@#]
// and at most 512 bytes. Raw URL-safe Base64 has no padding and stays
// inside that character set while preserving the adapter's JSON contract.
func encodeTwinPayload(payload []byte) string {
	return twinPayloadPrefix + base64.RawURLEncoding.EncodeToString(payload)
}

func decodeTwinPayload(raw string) ([]byte, error) {
	if strings.HasPrefix(raw, twinPayloadPrefix) {
		return base64.RawURLEncoding.DecodeString(strings.TrimPrefix(raw, twinPayloadPrefix))
	}
	// Retain local/backward compatibility for direct driver tests. Raw JSON
	// is not valid as a KubeEdge v1.23 twin value and is never emitted northbound.
	return []byte(raw), nil
}

func normalizeTwinTimestamp(raw string) string {
	raw = strings.TrimSpace(raw)
	if timestamp, err := time.Parse(time.RFC3339Nano, raw); err == nil {
		return timestamp.UTC().Format(time.RFC3339Nano)
	}
	return strings.ReplaceAll(raw, "+00:00", "Z")
}

func (c *CustomizedClient) DeviceDataWrite(visitor *VisitorConfig, _ string, propertyName string, data interface{}) error {
	if propertyName != "requestedAction" {
		return fmt.Errorf("robot property %q is not writable", propertyName)
	}
	return c.SetDeviceData(data, visitor)
}

func (c *CustomizedClient) SetDeviceData(data interface{}, visitor *VisitorConfig) error {
	if strings.TrimSpace(visitor.Field) != "requestedAction" {
		return nil
	}
	raw, ok := data.(string)
	if !ok {
		raw = fmt.Sprint(data)
	}
	raw = strings.TrimSpace(raw)
	if raw == "" || strings.EqualFold(raw, "NONE") {
		return nil
	}

	payload, err := decodeTwinPayload(raw)
	if err != nil {
		return fmt.Errorf("decode requestedAction: %w", err)
	}
	var command RobotCommand
	if err := json.Unmarshal(payload, &command); err != nil {
		return fmt.Errorf("requestedAction must contain command JSON: %w", err)
	}
	if strings.TrimSpace(command.CommandID) == "" {
		return errors.New("requestedAction command_id is required")
	}
	if strings.TrimSpace(command.Action) == "" {
		return errors.New("requestedAction action is required")
	}
	if command.Parameters == nil {
		command.Parameters = map[string]interface{}{}
	}
	compact, err := json.Marshal(command)
	if err != nil {
		return fmt.Errorf("encode requestedAction: %w", err)
	}
	if c.mqttClient == nil || !c.mqttClient.IsConnected() {
		return errors.New("robot MQTT client is not connected")
	}
	token := c.mqttClient.Publish(c.cmdTopic, 1, false, compact)
	if !token.WaitTimeout(5 * time.Second) {
		return fmt.Errorf("timeout publishing requestedAction to %s", c.cmdTopic)
	}
	if token.Error() != nil {
		return fmt.Errorf("publish requestedAction to %s: %w", c.cmdTopic, token.Error())
	}
	c.deviceMutex.Lock()
	c.lastCommand = encodeTwinPayload(compact)
	c.deviceMutex.Unlock()
	return nil
}

func (c *CustomizedClient) StopDevice() error {
	if c.mqttClient != nil && c.mqttClient.IsConnected() {
		c.mqttClient.Disconnect(250)
	}
	return nil
}

func (c *CustomizedClient) GetDeviceStates() (string, error) {
	if c.mqttClient == nil || !c.mqttClient.IsConnected() {
		return common.DeviceStatusOffline, nil
	}
	c.deviceMutex.RLock()
	state := c.state
	received := c.stateReceived
	c.deviceMutex.RUnlock()
	if received.IsZero() || time.Since(received) > time.Duration(c.StaleAfterSeconds)*time.Second {
		return common.DeviceStatusUnknown, nil
	}
	if !state.Connected {
		return common.DeviceStatusOffline, nil
	}
	if faultString(state.LastError) != "NONE" {
		return common.DeviceStatusUnhealthy, nil
	}
	return common.DeviceStatusOnline, nil
}

const maxTwinValueLength = 512

// compactRobotAck keeps the outcome fields and shrinks optional text until the
// encoded twin value fits KubeEdge's 512-byte limit.
func compactRobotAck(ack map[string]interface{}) []byte {
	body := map[string]interface{}{}
	for _, key := range []string{"command_id", "job_id", "status", "terminal", "variant",
		"timestamp", "evidence", "reason", "execution_seconds", "basis_version"} {
		if value, ok := ack[key]; ok && value != nil && value != "" {
			body[key] = value
		}
	}
	encode := func() []byte {
		payload, _ := json.Marshal(body)
		return payload
	}
	payload := encode()
	for _, drop := range []string{"basis_version", "execution_seconds", "variant", "evidence"} {
		if len(encodeTwinPayload(payload)) <= maxTwinValueLength {
			break
		}
		if reason, ok := body["reason"].(string); ok && len(reason) > 40 {
			body["reason"] = reason[:40]
			payload = encode()
			continue
		}
		delete(body, drop)
		payload = encode()
	}
	if len(encodeTwinPayload(payload)) > maxTwinValueLength {
		klog.Errorf("DREAM robot ack for %v still exceeds %d bytes after compaction", ack["command_id"], maxTwinValueLength)
	}
	return payload
}
