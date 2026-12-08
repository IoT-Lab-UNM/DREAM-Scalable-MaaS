# DREAM Scalable MaaS: Cloud-Edge Testbed for Distributed Intelligent Additive Manufacturing

[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
![Kubernetes](https://img.shields.io/badge/Kubernetes-cluster-326CE5)
![KubeEdge](https://img.shields.io/badge/KubeEdge-digital%20twins-0A7BBB)
![SDN](https://img.shields.io/badge/SDN-ONOS%20%2B%20OVS%20(OpenFlow%201.3)-555)

This repository holds the cloud-edge testbed of the IoT Laboratory at the University of New Mexico,
developed within the NSF-funded **DREAM** research center. It implements **Manufacturing-as-a-Service
(MaaS)** for **Distributed Intelligent Additive Manufacturing (DIAM)**: a remote user submits a
manufacturing request, and cloud microservices authorize it, check service-level conditions and
dispatch it through **device digital twins** to real machines at the edge, a **Creality Ender-3 3D
printer** and a **Freenove 4-DoF robotic arm**. The architecture is designed for multi-site MaaS
across the DREAM partners (UNM, NMSU, NMT and NTU).

<p align="center">
  <img src="figs/fig_architecture.png" width="900" alt="DREAM MaaS cloud-edge testbed architecture">
</p>

## Highlights

- **End-to-end MaaS control path on real hardware**:
  Web Order App → Job Manager → Policy Management → SLA Intelligence → KubeEdge DeviceTwin → mapper → physical device.
- **Fail-closed orchestration.** No device command is written without an explicit policy `ALLOW`
  and SLA `ADMIT`; an unavailable or malformed decision service blocks dispatch.
- **Device digital twins with KubeEdge.** Device and DeviceModel CRDs for the printer and the robot
  arm, synchronized between CloudCore and EdgeCore, with custom mappers (Go) at the edge.
- **Dependable command execution.** A command lifecycle (expiry, durable journal, idempotent replay,
  outcome evidence and reconciliation) makes every physical action safe and truthfully reported,
  validated in **1106 pre-registered hardware-in-the-loop trials** (see [`lifecycle/`](lifecycle/)).
- **Software-defined networking.** ONOS controller on the cloud node and Open vSwitch at the edge
  over OpenFlow 1.3, with a VXLAN overlay for edge traffic.
- **Closed-loop telemetry.** Edge telemetry agents report RTT, jitter and loss to SLA Intelligence;
  Prometheus/Grafana and Kafka (Strimzi) support monitoring and event streaming.
- **Edge security.** A security enforcement agent applies cloud-defined ACL and QoS policies on the
  edge switch.
- **Fault injection for experiments.** Per-edge delay, loss and network partitions (`tc netem`,
  `iptables`), with an automated experiment harness and analysis.

## Testbed

| Node | Role |
| --- | --- |
| `masternode` | Kubernetes control plane; experiment harness, time sync and fault control |
| `cloudnode` | Kubernetes worker (x86-64): CloudCore, ONOS, Job Manager, Policy, SLA, Web Order App, monitoring |
| `edgenode` | Edge/data-plane worker for SDN and edge-side enforcement functions |
| Raspberry Pi edge nodes (arm64) | KubeEdge EdgeCore with the printer mapper and OctoPrint (Ender-3), and the robot mapper, Mosquitto and robot adapter (Freenove arm) |

<p align="center">
  <img src="figs/fig_testbed_photo.png" width="700" alt="Cloud-edge testbed in the UNM IoT Laboratory">
</p>

## Repository map

| Folder | Content |
| --- | --- |
| [`kubernetes-deplyment/`](kubernetes-deplyment/) | Kubernetes cluster setup for the DIAM architecture |
| [`cloud_deployments/`](cloud_deployments/), [`edge_deployments/`](edge_deployments/) | CloudCore, ONOS and Kafka deployments; EdgeCore join, OVS/OpenFlow and edge agents |
| [`job_manager/`](job_manager/) | Cloud Job Manager: job store, dispatch through DeviceTwins, audit log |
| [`policy-management-system/`](policy-management-system/) | Policy decision service (default `DENY`, versioned rules) |
| [`SLA_intelligence/`](SLA_intelligence/) | SLA admission service driven by edge telemetry |
| [`dream-web-order-app-0.1.0/`](dream-web-order-app-0.1.0/), [`marketplace/`](marketplace/), [`remote_MaaS_client/`](remote_MaaS_client/) | User-facing ordering and marketplace components |
| [`DigitalTwin/`](DigitalTwin/) | DeviceModels and Devices for MaaS, and a DHT22 sensor twin example |
| [`Ender3_Printer/`](Ender3_Printer/), [`Robot_Arm/`](Robot_Arm/) | Printer (OctoPrint) and robot-arm integration |
| [`SDN-controller/`](SDN-controller/), [`OVS/`](OVS/) | ONOS + OVS + KubeEdge integration |
| [`telemetry_agent/`](telemetry_agent/), [`security-agent/`](security-agent/), [`monitoring/`](monitoring/), [`kafka/`](kafka/) | Telemetry, edge security, monitoring and event streaming |
| [`poc-wireguard-overlay/`](poc-wireguard-overlay/) | Proof of concept for a site-to-cloud WireGuard overlay |
| [`lifecycle/`](lifecycle/) | Dependable command lifecycle, experiments, trial records and paper figures |
| [`Demonstration/`](Demonstration/), [`maas-animator/`](maas-animator/) | Demonstration scripts and an animated MaaS walkthrough |

## Getting started

1. Deploy the Kubernetes cluster: [`kubernetes-deplyment/README.md`](kubernetes-deplyment/README.md)
2. Integrate ONOS, OVS and KubeEdge: [`SDN-controller/README.md`](SDN-controller/README.md)
3. Deploy the cloud services: [`job_manager/`](job_manager/README.md),
   [`policy-management-system/`](policy-management-system/README.md),
   [`SLA_intelligence/`](SLA_intelligence/README.md)
4. Connect the devices: [`Ender3_Printer/`](Ender3_Printer/README_octoprint_tutorial.md) and
   [`lifecycle/DEPLOY.md`](lifecycle/DEPLOY.md) for the mappers and the robot adapter

## Dependable command execution (IoT-J manuscript)

The folder `lifecycle/` holds the code, experiment harness, analysis and trial records of the
manuscript "From Twin State to Physical Action: Dependable Command Execution for Cloud-Edge
Manufacturing-as-a-Service (MaaS)" (H. B. Tsegaye et al., submitted to the IEEE Internet of
Things Journal). The tag `iotj-2026-submission` marks the version described in the paper.

<p align="center">
  <img src="figs/fig_lifecycle.png" width="420" alt="Cloud-side command lifecycle">
  &nbsp;
  <img src="figs/fig_truthful.png" width="430" alt="Truthful reported outcomes, baseline vs. lifecycle">
</p>

| Paper | Repository |
| --- | --- |
| M1-M4, printer edge (Algorithm 1) | `lifecycle/dreamprinter/` (KubeEdge mapper, Go) |
| M1-M4, robot edge | `lifecycle/dreamdevice/` (mapper, Go) and `lifecycle/robot-adapter/` |
| M5 reconciliation (Algorithm 2), Job Manager | `lifecycle/job_manager/` |
| Variants B0, Full, NoExpiry | one configuration switch, see `lifecycle/DEPLOY.md` |
| Experiments E1-E5, harness and fault injection | `lifecycle/experiments/` |
| Trial records and run log | `lifecycle/experiments/data/` (see `lifecycle/experiments/DATA.md`) |
| Figures | `lifecycle/paper-figures/` |

To reproduce the tables of Section VIII:

```
cd lifecycle/experiments
./analysis.py data/
```

The lifecycle versions of the Job Manager and the robot adapter in `lifecycle/` are the ones used
for the paper. The trials used twin freshness limits of 75 s (printer) and 25 s (robot) instead of
the 30 s default in `SLA_intelligence/`; Table IX of the paper lists every parameter.

## Related publications

- H. B. Tsegaye, P. M. Tshakwanda, A. Karukutla, R. Almaayn, Y. M. Worku, H. Kumar and
  M. Devetsikiotis, "SDN-Integrated Cloud-Edge Digital Twin Framework for Real-Time Monitoring in
  Additive Manufacturing," *IEEE CAMAD*, 2025. doi:[10.1109/CAMAD67323.2025.11229916](https://doi.org/10.1109/CAMAD67323.2025.11229916)
- H. B. Tsegaye, P. M. Tshakwanda, M. Devetsikiotis and P. Spachos, "A Cloud-Edge Microservices
  Architecture for Smart Healthcare: SDN-Based Medical Asset Management," *IEEE MeMeA*, 2025.
  doi:[10.1109/MeMeA65319.2025.11067988](https://doi.org/10.1109/MeMeA65319.2025.11067988)
- P. M. Tshakwanda, H. B. Tsegaye, R. Almaayn and M. Devetsikiotis, "Fortifying Multi-Agent
  Architectures in Smart Manufacturing: Leveraging Federated Learning and Blockchain for Security
  and Resilience," *IEEE CCNC*, 2025. doi:[10.1109/CCNC54725.2025.10975963](https://doi.org/10.1109/CCNC54725.2025.10975963)

## Gallery

<p align="center">
  <img src="figs/DREAM_MaaS_Busines_Model.gif" width="600" alt="DIAM network architecture for multi-site MaaS">
</p>
<p align="center">
  <img src="figs/microservices_cluster.png" width="600" alt="Participating nodes from the Kubernetes master node">
</p>
<p align="center">
  <img src="figs/monitoring.png" width="600" alt="Distributed pod scheduling in the cluster">
</p>

## Funding

This work is supported by the Research Center for Distributed Resilient and
Emergent-Intelligence-Based Additive Manufacturing (DREAM) under NSF E-RISE RII Award OIA-2417062.

## License

Apache License 2.0, see [LICENSE](LICENSE). Third-party components keep their own licenses
(for example, the Freenove robot-arm kit in `Robot_Arm/`).
