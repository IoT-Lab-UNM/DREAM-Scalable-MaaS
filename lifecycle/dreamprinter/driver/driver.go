package driver

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/kubeedge/mapper-framework/pkg/common"
)

const (
	defaultOctoPrintURL          = "http://127.0.0.1:5000"
	defaultStaleAfterSeconds     = 30
	defaultRequestTimeoutSeconds = 5
	defaultCommandStatePath      = "/var/lib/dream/printer-mapper/commands.json"
	twinPayloadPrefix            = "b64url:"
	maxTwinValueLength           = 512
)

var persistMutex sync.Mutex

// recoveredJournals records which command journals this process has already
// recovered. KubeEdge calls InitDevice again on every Device update (for example
// a desired-twin rewrite), on a fresh client inside the same process; only a real
// process start may turn in-flight commands into UNKNOWN.
var recoveredJournals sync.Map

func NewClient(protocol ProtocolConfig) (*CustomizedClient, error) {
	cfg := protocol.ConfigData
	if strings.TrimSpace(cfg.Adapter) != "octoprint-rest" {
		return nil, fmt.Errorf("unsupported DREAM adapter %q on printer mapper", cfg.Adapter)
	}
	if strings.TrimSpace(cfg.OctoPrintURL) == "" {
		cfg.OctoPrintURL = defaultOctoPrintURL
	}
	cfg.OctoPrintURL = strings.TrimRight(cfg.OctoPrintURL, "/")
	parsed, err := url.Parse(cfg.OctoPrintURL)
	if err != nil || parsed.Scheme == "" || parsed.Host == "" {
		return nil, fmt.Errorf("invalid octoprintURL %q", cfg.OctoPrintURL)
	}
	if cfg.StaleAfterSeconds <= 0 {
		cfg.StaleAfterSeconds = defaultStaleAfterSeconds
	}
	if cfg.RequestTimeoutSeconds <= 0 {
		cfg.RequestTimeoutSeconds = defaultRequestTimeoutSeconds
	}
	if strings.TrimSpace(cfg.CommandStatePath) == "" {
		cfg.CommandStatePath = defaultCommandStatePath
	}
	protocol.ConfigData = cfg

	return &CustomizedClient{
		ProtocolConfig: protocol,
		lastAck:        "NONE",
		lastCommand:    "NONE",
		processed:      make(map[string]string),
		variant:        variantFromEnv(),
		AckNotify:      make(chan struct{}, 1),
	}, nil
}

func (c *CustomizedClient) InitDevice() error {
	c.apiKey = strings.TrimSpace(os.Getenv("OCTOPRINT_API_KEY"))
	if c.apiKey == "" {
		return errors.New("OCTOPRINT_API_KEY is required")
	}
	c.httpClient = &http.Client{Timeout: time.Duration(c.RequestTimeoutSeconds) * time.Second}
	if err := c.loadCommandState(); err != nil {
		return err
	}
	if c.variant != VariantB0 {
		if _, done := recoveredJournals.LoadOrStore(c.CommandStatePath, true); !done {
			if err := c.recoverAfterRestart(); err != nil {
				recoveredJournals.Delete(c.CommandStatePath)
				return err
			}
		}
	}
	return c.refresh(true)
}

func (c *CustomizedClient) GetDeviceData(visitor *VisitorConfig) (interface{}, error) {
	if strings.TrimSpace(visitor.Source) != "octoprint-rest" {
		return nil, fmt.Errorf("unsupported visitor source %q", visitor.Source)
	}
	if err := c.refresh(false); err != nil {
		// Preserve the last snapshot, but expose loss of reachability immediately.
		c.deviceMutex.Lock()
		c.snapshot.Reachable = false
		c.snapshot.Fault = err.Error()
		c.snapshot.Updated = time.Now().UTC()
		c.deviceMutex.Unlock()
	}

	c.deviceMutex.RLock()
	snapshot := c.snapshot
	lastAck := c.lastAck
	lastCommand := c.lastCommand
	c.deviceMutex.RUnlock()

	switch strings.TrimSpace(visitor.Field) {
	case "availability":
		if snapshot.Reachable && physicalConnectionOnline(snapshot.ConnectionState) {
			return "ONLINE", nil
		}
		return "OFFLINE", nil
	case "printerState":
		state := snapshot.PrinterState
		if state == "" {
			state = snapshot.ConnectionState
		}
		if state == "" {
			state = "UNKNOWN"
		}
		return safeTwinScalar(state), nil
	case "activeJob":
		if strings.TrimSpace(snapshot.ActiveJob) == "" {
			return "NONE", nil
		}
		return safeTwinScalar(snapshot.ActiveJob), nil
	case "progress":
		return formatNumber(snapshot.Progress), nil
	case "nozzleTemperature":
		return formatNumber(snapshot.NozzleTemperature), nil
	case "bedTemperature":
		return formatNumber(snapshot.BedTemperature), nil
	case "commandAck":
		return lastAck, nil
	case "fault":
		if strings.TrimSpace(snapshot.Fault) == "" {
			return "NONE", nil
		}
		return safeTwinScalar(snapshot.Fault), nil
	case "requestedAction":
		return lastCommand, nil
	case "lastUpdate":
		if snapshot.Updated.IsZero() {
			return "NEVER", nil
		}
		return snapshot.Updated.UTC().Format(time.RFC3339Nano), nil
	default:
		return nil, fmt.Errorf("unsupported printer twin field %q", visitor.Field)
	}
}

func (c *CustomizedClient) DeviceDataWrite(visitor *VisitorConfig, _ string, propertyName string, data interface{}) error {
	if propertyName != "requestedAction" {
		return fmt.Errorf("printer property %q is not writable", propertyName)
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
		c.deviceMutex.Lock()
		c.lastCommand = "NONE"
		c.deviceMutex.Unlock()
		return nil
	}
	if len(raw) > maxTwinValueLength {
		return fmt.Errorf("requestedAction exceeds %d-byte twin limit", maxTwinValueLength)
	}

	payload, err := decodeTwinPayload(raw)
	if err != nil {
		return fmt.Errorf("decode requestedAction: %w", err)
	}
	var command PrinterCommand
	if err := json.Unmarshal(payload, &command); err != nil {
		return fmt.Errorf("requestedAction must contain command JSON: %w", err)
	}
	command.CommandID = strings.TrimSpace(command.CommandID)
	command.JobID = strings.TrimSpace(command.JobID)
	command.Action = strings.TrimSpace(command.Action)
	if command.CommandID == "" || command.Action == "" {
		return errors.New("requestedAction command_id and action are required")
	}
	if command.Parameters == nil {
		command.Parameters = map[string]interface{}{}
	}

	if c.variant != VariantB0 {
		c.deviceMutex.Lock()
		c.lastCommand = raw
		c.deviceMutex.Unlock()
		return c.handleLifecycle(command)
	}

	c.deviceMutex.Lock()
	c.lastCommand = raw
	if prior, exists := c.processed[command.CommandID]; exists {
		c.lastAck = prior
		c.deviceMutex.Unlock()
		return nil
	}
	c.deviceMutex.Unlock()

	// Persist before execution. A restart can never replay an action whose
	// outcome is uncertain, which is essential for physical equipment.
	inProgress := c.makeAck(command, "in_progress", "")
	if err := c.recordCommand(command.CommandID, inProgress); err != nil {
		return fmt.Errorf("persist command before execution: %w", err)
	}

	err = c.executeLogged(command)
	status := "succeeded"
	reason := ""
	if err != nil {
		status = "rejected"
		reason = truncate(err.Error(), 160)
	}
	terminal := c.makeAck(command, status, reason)
	if persistErr := c.recordCommand(command.CommandID, terminal); persistErr != nil {
		return fmt.Errorf("persist terminal acknowledgment: %w", persistErr)
	}
	return nil
}

func (c *CustomizedClient) executeCommand(command PrinterCommand) error {
	switch command.Action {
	case "status_refresh":
		return c.refresh(true)
	case "connect":
		return c.postJSON("/api/connection", map[string]interface{}{"command": "connect"})
	case "disconnect":
		return c.postJSON("/api/connection", map[string]interface{}{"command": "disconnect"})
	case "pause", "resume", "toggle_pause":
		action := strings.TrimSuffix(command.Action, "_pause")
		return c.postJSON("/api/job", map[string]interface{}{"command": "pause", "action": action})
	case "cancel":
		return c.postJSON("/api/job", map[string]interface{}{"command": "cancel"})
	case "select_file", "start_file", "print_file":
		origin := stringParameter(command.Parameters, "origin", "local")
		path := stringParameter(command.Parameters, "path", "")
		if origin != "local" {
			return rejectf("only OctoPrint local storage is allowed")
		}
		if path == "" || strings.Contains(path, "..") {
			return rejectf("a safe local file path is required")
		}
		start := command.Action == "start_file" || command.Action == "print_file"
		if start && !boolParameter(command.Parameters, "confirmPhysicalStart") {
			return rejectf(command.Action + " requires confirmPhysicalStart=true")
		}
		return c.postJSON("/api/files/local/"+escapeFilePath(path), map[string]interface{}{
			"command": "select",
			"print":   start,
		})
	default:
		return rejectf(fmt.Sprintf("unsupported printer action %q", command.Action))
	}
}

func (c *CustomizedClient) StopDevice() error { return nil }

func (c *CustomizedClient) GetDeviceStates() (string, error) {
	if err := c.refresh(false); err != nil {
		return common.DeviceStatusOffline, nil
	}
	c.deviceMutex.RLock()
	snapshot := c.snapshot
	c.deviceMutex.RUnlock()
	if !snapshot.Reachable || !physicalConnectionOnline(snapshot.ConnectionState) {
		return common.DeviceStatusOffline, nil
	}
	if snapshot.Fault != "" {
		return common.DeviceStatusUnhealthy, nil
	}
	return common.DeviceStatusOnline, nil
}

func (c *CustomizedClient) refresh(force bool) error {
	c.deviceMutex.Lock()
	defer c.deviceMutex.Unlock()
	if !force && !c.snapshot.Updated.IsZero() && time.Since(c.snapshot.Updated) < 2*time.Second {
		return nil
	}
	if c.httpClient == nil {
		return errors.New("OctoPrint HTTP client is not initialized")
	}

	var connection struct {
		Current struct {
			State string `json:"state"`
		} `json:"current"`
	}
	if _, err := c.getJSON("/api/connection", &connection); err != nil {
		return err
	}

	var job struct {
		Job struct {
			File struct {
				Name string `json:"name"`
			} `json:"file"`
		} `json:"job"`
		Progress struct {
			Completion *float64 `json:"completion"`
		} `json:"progress"`
	}
	if _, err := c.getJSON("/api/job", &job); err != nil {
		return err
	}

	var printer struct {
		State struct {
			Text  string `json:"text"`
			Error string `json:"error"`
		} `json:"state"`
		Temperature struct {
			Tool0 struct {
				Actual float64 `json:"actual"`
			} `json:"tool0"`
			Bed struct {
				Actual float64 `json:"actual"`
			} `json:"bed"`
		} `json:"temperature"`
	}
	printerStatus, printerErr := c.getJSON("/api/printer", &printer)
	if printerErr != nil && printerStatus != http.StatusConflict {
		return printerErr
	}

	c.snapshot = PrinterSnapshot{
		Reachable:         true,
		ConnectionState:   connection.Current.State,
		PrinterState:      printer.State.Text,
		ActiveJob:         job.Job.File.Name,
		NozzleTemperature: printer.Temperature.Tool0.Actual,
		BedTemperature:    printer.Temperature.Bed.Actual,
		Fault:             strings.TrimSpace(printer.State.Error),
		Updated:           time.Now().UTC(),
	}
	if job.Progress.Completion != nil {
		c.snapshot.Progress = *job.Progress.Completion
	}

	// OctoPrint retains the last printed filename after completion.
	// Treat it as historical metadata once the printer is Operational
	// and the completed progress has reached 100 percent.
	if strings.EqualFold(strings.TrimSpace(c.snapshot.PrinterState), "Operational") &&
		c.snapshot.Progress >= 100 {
		c.snapshot.ActiveJob = ""
	}
	if printerStatus == http.StatusConflict && c.snapshot.PrinterState == "" {
		c.snapshot.PrinterState = connection.Current.State
	}
	return nil
}

func (c *CustomizedClient) getJSON(path string, target interface{}) (int, error) {
	req, err := http.NewRequest(http.MethodGet, c.OctoPrintURL+path, nil)
	if err != nil {
		return 0, err
	}
	req.Header.Set("X-Api-Key", c.apiKey)
	resp, err := c.httpClient.Do(req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return resp.StatusCode, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return resp.StatusCode, fmt.Errorf("OctoPrint GET %s returned HTTP %d: %s", path, resp.StatusCode, truncate(string(body), 160))
	}
	if target != nil && len(body) > 0 {
		if err := json.Unmarshal(body, target); err != nil {
			return resp.StatusCode, err
		}
	}
	return resp.StatusCode, nil
}

func (c *CustomizedClient) postJSON(path string, body interface{}) error {
	payload, err := json.Marshal(body)
	if err != nil {
		return err
	}
	req, err := http.NewRequest(http.MethodPost, c.OctoPrintURL+path, bytes.NewReader(payload))
	if err != nil {
		return err
	}
	req.Header.Set("X-Api-Key", c.apiKey)
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.httpClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	responseBody, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("OctoPrint POST %s returned HTTP %d: %s", path, resp.StatusCode, truncate(string(responseBody), 160))
	}
	return nil
}

func (c *CustomizedClient) makeAck(command PrinterCommand, status, reason string) string {
	body := map[string]interface{}{
		"command_id":  command.CommandID,
		"job_id":      command.JobID,
		"action":      command.Action,
		"status":      status,
		"device_id":   "ender3-printer-01",
		"device_type": "ender3-printer",
		"timestamp":   time.Now().UTC().Format(time.RFC3339Nano),
	}
	if reason != "" {
		body["reason"] = reason
	}
	payload, _ := json.Marshal(body)
	encoded := encodeTwinPayload(payload)
	if len(encoded) > maxTwinValueLength {
		body["reason"] = truncate(reason, 48)
		payload, _ = json.Marshal(body)
		encoded = encodeTwinPayload(payload)
	}
	return encoded
}

func (c *CustomizedClient) recordCommand(commandID, ack string) error {
	persistMutex.Lock()
	defer persistMutex.Unlock()
	terminal := c.variant == VariantB0 || isTerminal(ackStatus(ack))
	c.deviceMutex.Lock()
	c.processed[commandID] = ack
	if terminal {
		// M6 slot semantics: in lifecycle variants commandAck carries only
		// terminal outcomes, so an intermediate state can never overwrite one.
		c.lastAck = ack
	}
	copyMap := make(map[string]string, len(c.processed))
	for key, value := range c.processed {
		copyMap[key] = value
	}
	c.deviceMutex.Unlock()

	if err := os.MkdirAll(filepath.Dir(c.CommandStatePath), 0750); err != nil {
		return err
	}
	payload, err := json.MarshalIndent(copyMap, "", "  ")
	if err != nil {
		return err
	}
	temporary := c.CommandStatePath + ".tmp"
	if c.variant == VariantB0 {
		if err := os.WriteFile(temporary, payload, 0600); err != nil {
			return err
		}
		return os.Rename(temporary, c.CommandStatePath)
	}
	// M3: the journal must be on disk before the printer is touched.
	if err := writeFileSync(temporary, payload); err != nil {
		return err
	}
	if err := os.Rename(temporary, c.CommandStatePath); err != nil {
		return err
	}
	if err := syncDir(filepath.Dir(c.CommandStatePath)); err != nil {
		return err
	}
	if terminal {
		c.notifyAck()
	}
	return nil
}

func writeFileSync(path string, payload []byte) error {
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_TRUNC, 0600)
	if err != nil {
		return err
	}
	if _, err := file.Write(payload); err != nil {
		file.Close()
		return err
	}
	if err := file.Sync(); err != nil {
		file.Close()
		return err
	}
	return file.Close()
}

func syncDir(dir string) error {
	handle, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer handle.Close()
	return handle.Sync()
}

// ackStatus returns the status field of an encoded acknowledgment.
func ackStatus(ack string) string {
	decoded, err := decodeTwinPayload(ack)
	if err != nil {
		return ""
	}
	var body struct {
		Status string `json:"status"`
	}
	if json.Unmarshal(decoded, &body) != nil {
		return ""
	}
	return body.Status
}

func (c *CustomizedClient) loadCommandState() error {
	payload, err := os.ReadFile(c.CommandStatePath)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("read command state: %w", err)
	}

	var stored map[string]string
	if err := json.Unmarshal(payload, &stored); err != nil {
		return fmt.Errorf("decode command state: %w", err)
	}

	latestAck := ""
	latestTimestamp := time.Time{}

	c.deviceMutex.Lock()
	defer c.deviceMutex.Unlock()

	for commandID, ack := range stored {
		c.processed[commandID] = ack

		decoded, decodeErr := decodeTwinPayload(ack)
		if decodeErr != nil {
			continue
		}

		var metadata struct {
			Timestamp string
		}
		if err := json.Unmarshal(decoded, &metadata); err != nil {
			continue
		}

		ackTimestamp, parseErr := time.Parse(
			time.RFC3339Nano,
			metadata.Timestamp,
		)
		if parseErr != nil {
			continue
		}

		if latestAck == "" || ackTimestamp.After(latestTimestamp) {
			latestAck = ack
			latestTimestamp = ackTimestamp
		}
	}

	if latestAck != "" {
		c.lastAck = latestAck
	}

	return nil
}

// recoverAfterRestart (M4) turns journal entries that were executing when the
// mapper stopped into UNKNOWN: the printer may or may not have acted.
func (c *CustomizedClient) recoverAfterRestart() error {
	c.deviceMutex.RLock()
	pending := make(map[string]string)
	for id, ack := range c.processed {
		if status := ackStatus(ack); status == "in_progress" || status == "executing" {
			pending[id] = ack
		}
	}
	c.deviceMutex.RUnlock()
	for id, ack := range pending {
		decoded, _ := decodeTwinPayload(ack)
		var command PrinterCommand
		_ = json.Unmarshal(decoded, &command)
		command.CommandID = id
		if err := c.recordCommand(id, c.makeLifecycleAck(command, "unknown", "mapper_restart_during_execution", "")); err != nil {
			return err
		}
	}
	return nil
}

func physicalConnectionOnline(state string) bool {
	normalized := strings.ToLower(strings.TrimSpace(state))
	if normalized == "" || normalized == "closed" || strings.Contains(normalized, "error") || strings.Contains(normalized, "offline") {
		return false
	}
	return true
}

func formatNumber(value float64) string {
	return strconv.FormatFloat(value, 'f', 2, 64)
}

func safeTwinScalar(value string) string {
	value = strings.TrimSpace(value)
	if value == "" {
		return "NONE"
	}
	if len(value) <= maxTwinValueLength {
		safe := true
		for _, char := range value {
			if !(char >= 'a' && char <= 'z') && !(char >= 'A' && char <= 'Z') &&
				!(char >= '0' && char <= '9') && !strings.ContainsRune("-_.,:/@#", char) {
				safe = false
				break
			}
		}
		if safe {
			return value
		}
	}
	return encodeTwinPayload([]byte(value))
}

func encodeTwinPayload(payload []byte) string {
	return twinPayloadPrefix + base64.RawURLEncoding.EncodeToString(payload)
}

func decodeTwinPayload(raw string) ([]byte, error) {
	if strings.HasPrefix(raw, twinPayloadPrefix) {
		return base64.RawURLEncoding.DecodeString(strings.TrimPrefix(raw, twinPayloadPrefix))
	}
	return []byte(raw), nil
}

func escapeFilePath(path string) string {
	parts := strings.Split(strings.TrimLeft(path, "/"), "/")
	for index, part := range parts {
		parts[index] = url.PathEscape(part)
	}
	return strings.Join(parts, "/")
}

func stringParameter(parameters map[string]interface{}, name, fallback string) string {
	value, ok := parameters[name]
	if !ok {
		return fallback
	}
	text, ok := value.(string)
	if !ok {
		return fallback
	}
	return strings.TrimSpace(text)
}

func boolParameter(parameters map[string]interface{}, name string) bool {
	value, ok := parameters[name]
	if !ok {
		return false
	}
	result, ok := value.(bool)
	return ok && result
}

func truncate(value string, limit int) string {
	value = strings.TrimSpace(value)
	if len(value) <= limit {
		return value
	}
	return value[:limit]
}
