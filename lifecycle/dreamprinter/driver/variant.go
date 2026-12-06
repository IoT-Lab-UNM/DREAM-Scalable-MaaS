package driver

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

// Variants (env DREAM_VARIANT):
//
//	b0         original v0.1.0 behaviour
//	full       M1-M4: expiry, precondition, crash-safe journal, UNKNOWN on restart
//	no_expiry  full without M1/M2 (ablation)
//	no_idem    full without M3 duplicate suppression (ablation)
const (
	VariantB0       = "b0"
	VariantFull     = "full"
	VariantNoExpiry = "no_expiry"
	VariantNoIdem   = "no_idem"
)

func variantFromEnv() string {
	switch v := strings.ToLower(strings.TrimSpace(os.Getenv("DREAM_VARIANT"))); v {
	case VariantFull, VariantNoExpiry, VariantNoIdem:
		return v
	default:
		return VariantB0
	}
}

// Terminal statuses reported in commandAck. "in_progress" (B0) and "executing"
// are journal-only intermediate states.
var terminalStatus = map[string]bool{
	"succeeded": true, "failed": true, "rejected": true, "expired": true, "unknown": true,
}

func isTerminal(status string) bool { return terminalStatus[status] }

// errValidation marks a command the edge refused without touching the device
// (reported as "rejected"); any other execution error is reported as "failed".
type errValidation struct{ msg string }

func (e errValidation) Error() string { return e.msg }

func rejectf(msg string) error { return errValidation{msg: msg} }

func isValidation(err error) bool {
	var v errValidation
	return errors.As(err, &v)
}

func (c *CustomizedClient) clock() time.Time {
	if c.now != nil {
		return c.now()
	}
	return time.Now()
}

// expired reports whether the command's TTL has passed (M2). A command without
// expires_at never expires, so B0-era job managers keep working.
func (c *CustomizedClient) expired(command PrinterCommand) bool {
	raw := strings.TrimSpace(command.ExpiresAt)
	if raw == "" {
		return false
	}
	deadline, err := time.Parse(time.RFC3339Nano, raw)
	if err != nil {
		return true // an unreadable deadline is treated as passed: fail safe
	}
	return c.clock().After(deadline)
}

// preconditionFailure checks the device state at the edge just before acting
// (M1). It uses a fresh OctoPrint read, not the cloud's view.
func (c *CustomizedClient) preconditionFailure(command PrinterCommand) string {
	if err := c.refresh(true); err != nil {
		return "octoprint_unreachable"
	}
	c.deviceMutex.RLock()
	snap := c.snapshot
	c.deviceMutex.RUnlock()
	if !snap.Reachable || !physicalConnectionOnline(snap.ConnectionState) {
		return "printer_offline"
	}
	switch command.Action {
	case "select_file", "start_file", "print_file":
		if snap.Fault != "" {
			return "printer_fault"
		}
		if !strings.EqualFold(strings.TrimSpace(snap.PrinterState), "Operational") {
			return "printer_not_operational(" + safeTwinScalar(snap.PrinterState) + ")"
		}
		if strings.TrimSpace(snap.ActiveJob) != "" {
			return "printer_has_active_job"
		}
	}
	return ""
}

func (c *CustomizedClient) notifyAck() {
	if c.AckNotify == nil {
		return
	}
	select {
	case c.AckNotify <- struct{}{}:
	default: // a push is already pending
	}
}

// commandLocks holds one mutex per journal path. Every client of a device in
// this process shares it, so commands on one device run one at a time.
var commandLocks sync.Map

func (c *CustomizedClient) commandLock() *sync.Mutex {
	lock, _ := commandLocks.LoadOrStore(c.CommandStatePath, &sync.Mutex{})
	return lock.(*sync.Mutex)
}

// mergeJournal adds to this client's map every journal entry written by another
// client of the same device. A terminal entry on disk replaces a non-terminal one
// in memory; nothing on disk is ever downgraded. Call it holding commandLock.
func (c *CustomizedClient) mergeJournal() error {
	payload, err := os.ReadFile(c.CommandStatePath)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	var stored map[string]string
	if err := json.Unmarshal(payload, &stored); err != nil {
		return err
	}
	c.deviceMutex.Lock()
	defer c.deviceMutex.Unlock()
	for id, ack := range stored {
		mine, ok := c.processed[id]
		if !ok || (!isTerminal(ackStatus(mine)) && isTerminal(ackStatus(ack))) {
			c.processed[id] = ack
		}
	}
	return nil
}

// handleLifecycle runs one command under M1-M4.
func (c *CustomizedClient) handleLifecycle(command PrinterCommand) error {
	// One command at a time per device. Without this, two deliveries of the same
	// command_id could both pass the duplicate check before either journaled it,
	// and two different commands could both pass the precondition before either
	// acted.
	lock := c.commandLock()
	lock.Lock()
	defer lock.Unlock()
	// KubeEdge may run a second client for the same device in this process
	// (InitDevice on every Device update), each with its own in-memory map, so
	// the duplicate check reads the durable journal, not only this client's copy.
	if err := c.mergeJournal(); err != nil {
		return fmt.Errorf("read journal before command: %w", err)
	}
	id := command.CommandID
	c.deviceMutex.RLock()
	prior, exists := c.processed[id]
	c.deviceMutex.RUnlock()
	if exists && c.variant != VariantNoIdem {
		// M3: never act twice. Re-expose the first terminal outcome.
		if isTerminal(ackStatus(prior)) {
			c.deviceMutex.Lock()
			c.lastAck = prior
			c.deviceMutex.Unlock()
			c.notifyAck()
		}
		return nil
	}
	if c.variant != VariantNoExpiry {
		if c.expired(command) { // M2
			return c.recordCommand(id, c.makeLifecycleAck(command, "expired", "ttl_passed_before_execution", ""))
		}
		if reason := c.preconditionFailure(command); reason != "" { // M1
			return c.recordCommand(id, c.makeLifecycleAck(command, "rejected", "precondition: "+reason, ""))
		}
	}
	// M3: journaled and fsync'd before the printer is touched.
	if err := c.recordCommand(id, c.makeLifecycleAck(command, "executing", "", "")); err != nil {
		return fmt.Errorf("persist command before execution: %w", err)
	}
	err := c.executeLogged(command)
	status, reason, evidence := "succeeded", "", "octoprint_accepted"
	if err != nil {
		evidence = ""
		reason = truncate(err.Error(), 160)
		var urlErr *url.Error
		switch {
		case isValidation(err):
			status = "rejected"
		case errors.As(err, &urlErr) && urlErr.Timeout() && command.Action != "status_refresh":
			status = "unknown" // the request may have reached OctoPrint
		default:
			status = "failed"
		}
	}
	return c.recordCommand(id, c.makeLifecycleAck(command, status, reason, evidence))
}

func (c *CustomizedClient) makeLifecycleAck(command PrinterCommand, status, reason, evidence string) string {
	body := map[string]interface{}{
		"command_id":  command.CommandID,
		"job_id":      command.JobID,
		"action":      command.Action,
		"status":      status,
		"terminal":    isTerminal(status),
		"variant":     c.variant,
		"device_id":   "ender3-printer-01",
		"device_type": "ender3-printer",
		"timestamp":   c.clock().UTC().Format(time.RFC3339Nano),
	}
	if command.BasisVersion != "" {
		body["basis_version"] = command.BasisVersion
	}
	if evidence != "" {
		body["evidence"] = evidence
	}
	if reason != "" {
		body["reason"] = reason
	}
	payload, _ := json.Marshal(body)
	encoded := encodeTwinPayload(payload)
	if len(encoded) > maxTwinValueLength {
		body["reason"] = truncate(reason, 40)
		delete(body, "device_type")
		payload, _ = json.Marshal(body)
		encoded = encodeTwinPayload(payload)
	}
	return encoded
}

// executeLogged runs a command against OctoPrint and appends one line to
// actions.jsonl next to the journal, in every variant: the ground truth for
// counting physical actions per command (invariant S2) and edge timing.
func (c *CustomizedClient) executeLogged(command PrinterCommand) error {
	start := time.Now()
	err := c.executeCommand(command)
	entry := map[string]interface{}{
		"command_id": command.CommandID,
		"action":     command.Action,
		"variant":    c.variant,
		"t_start":    float64(start.UnixNano()) / 1e9,
		"t_end":      float64(time.Now().UnixNano()) / 1e9,
	}
	if err != nil {
		entry["error"] = truncate(err.Error(), 160)
	}
	if line, marshalErr := json.Marshal(entry); marshalErr == nil {
		path := filepath.Join(filepath.Dir(c.CommandStatePath), "actions.jsonl")
		if file, openErr := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0600); openErr == nil {
			_, _ = file.Write(append(line, '\n'))
			_ = file.Close()
		}
	}
	return err
}
