### Scalable DIAM Network Architecture for Multi-Site MaaS between UNM, NMSU, NMT, and NTU

This repository implements a scalable cloud-edge network architecture for Distributed Intelligent Additive Manufacturing (DIAM) and multi-site Manufacturing-as-a-Service (MaaS). It supports remote job submission, policy-aware service selection, telemetry-driven orchestration, and edge-side enforcement across geographically distributed manufacturing sites.

This repo is dedicated to:

* Implementing a multi-site MaaS workflow where a remote client submits a print order to the CloudNode, and the cloud orchestration layer selects the most appropriate site and printer based on policy, SLA, and system conditions.
* Defining the CloudNode application and control-plane microservices, including the Web Order App, Marketplace, Job Manager, Policy Management System, SLA Intelligence, and SDN Controller.
* Establishing a closed-loop orchestration framework in which telemetry from the edge is continuously streamed back to the cloud for monitoring, re-scoring, and dynamic decision-making.
* Integrating an edge-side Security Enforcement Agent that applies cloud-defined ACL and QoS policies to protect and segment manufacturing traffic.
* Extending the architecture with Kubernetes and KubeEdge to support cloud-edge orchestration across standard cluster nodes and remote edge gateways.
* Supporting SDN-based edge networking using ONOS and Open vSwitch (OVS), with KubeEdge-enabled edge expansion for device-side integration and future sensor-driven telemetry workflows.

## Dependable command execution (IoT-J manuscript)

The folder `lifecycle/` holds the code, experiment harness, analysis and trial records of the
manuscript "From Twin State to Physical Action: Dependable Command Execution for Cloud-Edge
Manufacturing-as-a-Service (MaaS)" (H. B. Tsegaye et al., submitted to the IEEE Internet of
Things Journal). The tag `iotj-2026-submission` marks the version described in the paper.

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

The other top-level folders hold the wider DREAM MaaS testbed (SDN controller, SLA Intelligence,
policy, web order app, monitoring). The lifecycle versions of the Job Manager and the robot
adapter in `lifecycle/` are the ones used for the paper. The trials used twin freshness limits of
75 s (printer) and 25 s (robot) instead of the 30 s default in `SLA_intelligence/`; Table IX of the
paper lists every parameter.

This work is funded by the Research Center for Distributed Resilient and Emergent-Intelligence-Based
Additive Manufacturing (DREAM) under NSF E-RISE RII Award OIA-2417062.

## Current deployment status

The current testbed has been successfully deployed with the following nodes:

* **masternode** – Kubernetes control-plane node
* **cloudnode** – cloud worker node hosting CloudCore and cloud-side services
* **edgenode** – edge/data-plane worker node for SDN and edge-side enforcement functions
* **pigateway** – Raspberry Pi gateway connected through KubeEdge EdgeCore

The currently running environment includes:

* A healthy Kubernetes cluster
* KubeEdge successfully deployed with:
  * **CloudCore** running on `cloudnode`
  * **EdgeCore** running on `pigateway`
* Flannel excluded from `pigateway` to avoid conflict with the edge-specific setup
* Cloud-side and edge-side KubeEdge components successfully registered and running

## Start setup

### 1. Deploy the Kubernetes cluster for network orchestration

Follow the README in this directory:

```bash
/kubernetes-deployment/README.md
```

---
<img src="figs/DREAM_MaaS_Busines_Model.gif" width="600" alt="DIAM Network Architecture for Multi-Site MaaS (GIF)">
<!-- ![DIAM Network Architecture for Multi-Site MaaS webm](figs/DREAM_MaaS_Busines_Model.gif) -->

---
<img src="figs/fig_testbed_photo.png" width="600" alt="Local cloud-edge testbed">
<!-- ![local cloud-edge network](figs/fig_testbed_photo.png) -->

---
<img src="figs/microservices_cluster.png" width="600" alt="Participating nodes from k8s masternode">
<!-- ![Cluster with participating nodes](figs/microservices_cluster.png) -->

---
<img src="figs/monitoring.png" width="600" alt="Distributed pod sceheduling in the cluster">
<!-- ![Scheduled pod in the cluster](figs/monitoring.png) -->
