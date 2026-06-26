# Copyright (c) ShellHub
# Apache-2.0
from __future__ import annotations

DOCUMENTATION = r"""
name: devices
short_description: ShellHub devices inventory source
description:
  - Builds an Ansible inventory from the devices registered in a ShellHub namespace.
  - Each host connects through the ShellHub SSH gateway using the device SSHID,
    so machines behind NAT are reachable with no public IP and no inbound ports.
extends_documentation_fragment:
  - constructed
  - inventory_cache
options:
  plugin:
    description: Token that ensures this is a source file for this plugin.
    required: true
    choices: ['shellhub.cloud.devices']
  api_url:
    description: ShellHub server URL.
    type: str
    default: https://cloud.shellhub.io
    env:
      - name: SHELLHUB_API_URL
  api_key:
    description: A ShellHub namespace API key. The namespace is resolved from the key.
    type: str
    required: true
    env:
      - name: SHELLHUB_API_KEY
  ssh_host:
    description: Host Ansible connects to (the ShellHub SSH gateway). Defaults to the api_url host.
    type: str
    env:
      - name: SHELLHUB_SSH_HOST
  ssh_port:
    description: ShellHub SSH gateway port.
    type: int
    default: 22
    env:
      - name: SHELLHUB_SSH_PORT
  ssh_user:
    description: Login user on the devices (the user part of the SSHID).
    type: str
    default: root
    env:
      - name: SHELLHUB_SSH_USER
  ssh_key:
    description: Path to the private key whose public key is registered in ShellHub.
    type: str
    env:
      - name: SHELLHUB_SSH_KEY
"""

EXAMPLES = r"""
# shellhub.yml — an inventory source file
plugin: shellhub.cloud.devices
api_url: https://cloud.shellhub.io
ssh_user: root
ssh_key: ~/.ssh/id_ed25519
# turn each ShellHub tag into an Ansible group (tag_production, tag_region_us, ...)
keyed_groups:
  - key: shellhub_tags
    prefix: tag
# only online devices, as a host filter
# compose:
#   is_up: shellhub_online
"""

import json
import urllib.request
from urllib.parse import urlsplit

from ansible.errors import AnsibleError
from ansible.plugins.inventory import BaseInventoryPlugin, Constructable, Cacheable


class InventoryModule(BaseInventoryPlugin, Constructable, Cacheable):
    NAME = "shellhub.cloud.devices"

    def verify_file(self, path):
        if super().verify_file(path):
            return path.endswith(("shellhub.yml", "shellhub.yaml"))
        return False

    def _fetch_devices(self, api_url, api_key, per_page=100):
        """Page through accepted devices, using X-Total-Count as the stop signal."""
        devices, page = [], 1
        while True:
            url = f"{api_url}/api/devices?status=accepted&page={page}&per_page={per_page}"
            req = urllib.request.Request(url, headers={"X-API-Key": api_key})
            with urllib.request.urlopen(req, timeout=15) as resp:
                total = int(resp.headers.get("X-Total-Count", 0))
                batch = json.load(resp)
            devices.extend(batch)
            if not batch or len(devices) >= total:
                break
            page += 1
        return devices

    def parse(self, inventory, loader, path, cache=True):
        super().parse(inventory, loader, path, cache)
        self._read_config_data(path)

        api_url = self.get_option("api_url").rstrip("/")
        api_key = self.get_option("api_key")
        ssh_host = self.get_option("ssh_host") or urlsplit(api_url).hostname
        ssh_port = self.get_option("ssh_port")
        ssh_user = self.get_option("ssh_user")
        ssh_key = self.get_option("ssh_key")

        # cache the API result per the inventory_cache fragment
        cache_key = self.get_cache_key(path)
        use_cache = self.get_option("cache") and cache
        devices = None
        if use_cache:
            try:
                devices = self._cache[cache_key]
            except KeyError:
                pass
        if devices is None:
            try:
                devices = self._fetch_devices(api_url, api_key)
            except Exception as exc:
                raise AnsibleError(f"ShellHub inventory: {exc}")
            if self.get_option("cache"):
                self._cache[cache_key] = devices

        self.inventory.add_group("shellhub")
        strict = self.get_option("strict")

        for d in devices:
            name, ns = d["name"], d["namespace"]
            self.inventory.add_host(name, group="shellhub")
            self.inventory.set_variable(name, "ansible_host", ssh_host)
            self.inventory.set_variable(name, "ansible_port", int(ssh_port))
            self.inventory.set_variable(name, "ansible_user", f"{ssh_user}@{ns}.{name}")
            if ssh_key:
                self.inventory.set_variable(name, "ansible_ssh_private_key_file", ssh_key)
            # ShellHub facts exposed to constructed/keyed_groups
            tags = [t["name"] if isinstance(t, dict) else t for t in (d.get("tags") or [])]
            self.inventory.set_variable(name, "shellhub_tags", tags)
            self.inventory.set_variable(name, "shellhub_online", d.get("online"))
            self.inventory.set_variable(name, "shellhub_namespace", ns)

            hostvars = self.inventory.get_host(name).get_vars()
            self._set_composite_vars(self.get_option("compose"), hostvars, name, strict=strict)
            self._add_host_to_composed_groups(self.get_option("groups"), hostvars, name, strict=strict)
            self._add_host_to_keyed_groups(self.get_option("keyed_groups"), hostvars, name, strict=strict)
