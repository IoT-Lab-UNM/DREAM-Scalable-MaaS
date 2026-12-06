package driver

import (
	"sync"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"
	"github.com/kubeedge/mapper-framework/pkg/common"
)

// CustomizedDev is the customized device configuration and client information.
type CustomizedDev struct {
	Instance         common.DeviceInstance
	CustomizedClient *CustomizedClient
}

// CustomizedClient owns one device's southbound connection and latest state.
type CustomizedClient struct {
	deviceMutex sync.RWMutex
	ProtocolConfig

	mqttClient mqtt.Client
	stateTopic string
	ackTopic   string
	cmdTopic   string

	state         RobotState
	stateReceived time.Time
	lastAck       string
	lastCommand   string

	// variant: "b0" keeps every adapter ack in the slot (original); any other
	// value keeps only terminal outcomes and signals AckNotify (M6).
	variant   string
	// activeJob is the job whose command the adapter is executing right now
	// (non-b0 only). Cleared by that command's terminal ack, so a finished
	// job never leaves the robot looking busy (currentTask).
	activeJob string
	AckNotify chan struct{}
}

type ProtocolConfig struct {
	ProtocolName string `json:"protocolName"`
	ConfigData   `json:"configData"`
}

// ConfigData is declared in the Device CR and keeps the mapper reusable.
type ConfigData struct {
	Adapter           string `json:"adapter"`
	MQTTHost          string `json:"mqttHost"`
	MQTTPort          int    `json:"mqttPort"`
	SiteID            string `json:"siteID"`
	DeviceID          string `json:"deviceID"`
	StateTopic        string `json:"stateTopic,omitempty"`
	AckTopic          string `json:"ackTopic,omitempty"`
	CommandTopic      string `json:"commandTopic,omitempty"`
	StaleAfterSeconds int    `json:"staleAfterSeconds,omitempty"`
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

type RobotState struct {
	Connected         bool        `json:"connected"`
	Server            string      `json:"server"`
	QueueCount        int         `json:"queue_count"`
	LastServerMessage string      `json:"last_server_message"`
	LastError         interface{} `json:"last_error"`
	Timestamp         string      `json:"timestamp"`
}

type RobotCommand struct {
	CommandID  string                 `json:"command_id"`
	JobID      string                 `json:"job_id"`
	Action     string                 `json:"action"`
	Parameters map[string]interface{} `json:"parameters"`
	// Lifecycle fields, forwarded unchanged to the adapter.
	BasisVersion string `json:"basis_version,omitempty"`
	ExpiresAt    string `json:"expires_at,omitempty"`
}
