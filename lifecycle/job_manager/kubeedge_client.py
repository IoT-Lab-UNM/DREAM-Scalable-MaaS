import os
import time

from kubernetes import client, config

from core import command_id_of
from kubernetes.client.rest import ApiException


GROUP = "devices.kubeedge.io"
VERSION = "v1beta1"
DEVICE_PLURAL = "devices"
STATUS_PLURAL = "devicestatuses"


class KubeEdgeClient:
    def __init__(self):
        if os.getenv("KUBERNETES_SERVICE_HOST"):
            config.load_incluster_config()
        else:
            config.load_kube_config()
        self.api = client.CustomObjectsApi()

    def device_status(self, namespace, name):
        return self.api.get_namespaced_custom_object(
            GROUP, VERSION, namespace, STATUS_PLURAL, name
        )

    def list_statuses(self, namespace):
        return self.api.list_namespaced_custom_object(
            GROUP, VERSION, namespace, STATUS_PLURAL
        ).get("items", [])

    def requested_action(self, namespace, name):
        """Current desired requestedAction value (the command the cloud is asking for)."""
        device = self.api.get_namespaced_custom_object(GROUP, VERSION, namespace, DEVICE_PLURAL, name)
        for item in device.get("spec", {}).get("properties", []):
            if item.get("name") == "requestedAction":
                return (item.get("desired") or {}).get("value")
        return None

    def replace_requested_action_if(self, namespace, name, command_id, value, metadata=None):
        """Write requestedAction only while it still holds `command_id`'s command.

        Read and replace are one resourceVersion-checked update, so a newer job's
        command written in between is never overwritten. Returns True if written."""
        for attempt in range(5):
            device = self.api.get_namespaced_custom_object(GROUP, VERSION, namespace, DEVICE_PLURAL, name)
            properties = device.get("spec", {}).get("properties", [])
            target = next((item for item in properties if item.get("name") == "requestedAction"), None)
            if target is None:
                raise RuntimeError(f"{name} has no requestedAction property")
            if command_id_of((target.get("desired") or {}).get("value")) != command_id:
                return False
            desired = {"value": value}
            if metadata:
                desired["metadata"] = {key: str(val) for key, val in metadata.items()}
            target["desired"] = desired
            try:
                self.api.replace_namespaced_custom_object(GROUP, VERSION, namespace, DEVICE_PLURAL, name, device)
                return True
            except ApiException as exc:
                if exc.status != 409 or attempt == 4:
                    raise
                time.sleep(0.2 * (attempt + 1))
        return False

    def set_requested_action(self, namespace, name, value, metadata=None):
        for attempt in range(5):
            device = self.api.get_namespaced_custom_object(
                GROUP, VERSION, namespace, DEVICE_PLURAL, name
            )
            properties = device.get("spec", {}).get("properties", [])
            target = next((item for item in properties if item.get("name") == "requestedAction"), None)
            if target is None:
                raise RuntimeError(f"{name} has no requestedAction property")
            desired = {"value": value}
            if metadata:
                desired["metadata"] = {key: str(val) for key, val in metadata.items()}
            target["desired"] = desired
            try:
                return self.api.replace_namespaced_custom_object(
                    GROUP, VERSION, namespace, DEVICE_PLURAL, name, device
                )
            except ApiException as exc:
                if exc.status != 409 or attempt == 4:
                    raise
                time.sleep(0.2 * (attempt + 1))
