package driver

import (
	"net/http"
	"sync"
	"time"

	"github.com/kubeedge/mapper-framework/pkg/common"
)

type CustomizedDev struct {
	Instance         common.DeviceInstance
	CustomizedClient *CustomizedClient
}

type CustomizedClient struct {
	deviceMutex sync.RWMutex
	ProtocolConfig

	httpClient  *http.Client
	apiKey      string
	snapshot    PrinterSnapshot
	lastAck     string
	lastCommand string
	processed   map[string]string

	// variant selects B0 (original) or the M1-M4 lifecycle; see variant.go.
	variant string
	// AckNotify is signalled (non-blocking) whenever a terminal acknowledgment
	// is recorded, so the twin loop can push commandAck immediately (M6).
	AckNotify chan struct{}
	// now is replaceable in tests.
	now func() time.Time
}

type ProtocolConfig struct {
	ProtocolName string `json:"protocolName"`
	ConfigData   `json:"configData"`
}

type ConfigData struct {
	Adapter               string `json:"adapter"`
	OctoPrintURL          string `json:"octoprintURL"`
	StaleAfterSeconds     int    `json:"staleAfterSeconds,omitempty"`
	RequestTimeoutSeconds int    `json:"requestTimeoutSeconds,omitempty"`
	CommandStatePath      string `json:"commandStatePath,omitempty"`
}

type VisitorConfig struct {
	ProtocolName      string `json:"protocolName"`
	VisitorConfigData `json:"configData"`
}

type VisitorConfigData struct {
	DataType string `json:"dataType"`
	Field    string `json:"field"`
	Source   string `json:"source"`
}

type PrinterSnapshot struct {
	Reachable         bool
	ConnectionState   string
	PrinterState      string
	ActiveJob         string
	Progress          float64
	NozzleTemperature float64
	BedTemperature    float64
	Fault             string
	Updated           time.Time
}

type PrinterCommand struct {
	CommandID  string                 `json:"command_id"`
	JobID      string                 `json:"job_id"`
	Action     string                 `json:"action"`
	Parameters map[string]interface{} `json:"parameters"`
	// Lifecycle fields (ignored by B0).
	BasisVersion string `json:"basis_version,omitempty"`
	ExpiresAt    string `json:"expires_at,omitempty"`
}
