# Proxmox Virtual Environment (PVE) installer for Hetzner dedicated servers

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

**Install a standalone Proxmox VE node on a Hetzner dedicated server directly
from its Linux rescue system, using the original upstream ISOs.**

Run
[`pve-install-hetzner`](https://foundata.com/en/projects/proxmox-pve-installer-hetzner/)
over SSH without using Hetzner's `installimage` or requesting a remote
console from support. Follow the guided installation, or use `plan` to review
a TOML answer file before installing. Storage defaults to a ZFS mirror.

<!-- rumdl-disable MD033 -->
<!-- HTML for consistent rendering across limited platform parsers -->
<div align="center" id="project-readme-header">
<br>
<br>

**⭐ Found this useful? Support open-source and star this project:**

[![GitHub repository](https://img.shields.io/github/stars/foundata/proxmox-pve-installer-hetzner.svg)](https://github.com/foundata/proxmox-pve-installer-hetzner)

<br>
</div>
<!-- rumdl-enable MD033 -->

## Table of contents<a id="toc"></a>

- [Features](#features)
- [Demo](#demo)
  - [Screenshots](#demo-screenshots)
- [Installation](#installation)
- [Usage](#usage)
  - [From rescue to first login](#quick-start)
  - [Network designs](#network-designs)
  - [Scripted installation](#automation)
- [Storage layouts](#storage)
- [Disk firmware and Secure Boot](#firmware)
- [Network and repository settings](#network-repositories)
- [Compatibility](#compatibility)
- [Verification and recovery](#recovery)
  - [Post-boot checks](#post-boot)
  - [Troubleshooting](#troubleshooting)
- [FAQ](#faq)
  - [How do I choose the private IPv4 subnets during installation?](#choose-subnets)
  - [How do I change a private IPv4 subnet after installation?](#change-subnets)
  - [How do I expose a VM to the internet?](#publish-service)
  - [How do I add a workload subnet?](#workload-subnets)
- [Contributing](#contributing)
- [Licensing, copyright](#licensing-copyright)
  - [Trademarks](#trademarks)
- [Author information](#author-information)

## Features<a id="features"></a>

- **Install directly on the physical disks.** The tool starts a temporary
  virtual machine (VM) in the rescue system itself and boots the official
  Proxmox VE installer with the selected disks attached to the VM. After the
  server reboots, the rescue system and the temporary VM are gone, and Proxmox
  VE runs on the physical server.
- **Configure the public uplink, private guest network, package sources and
  management access before networking starts** on the first physical boot.
- **Support for many disk layouts**.
- Choose BIOS or UEFI for the disks independently of how rescue booted. With
  ZFS, each disk's boot entries select the new pool by GUID, so another drive
  can hold a pool with the same name.

## Demo<a id="demo"></a>

### Screenshots<a id="demo-screenshots"></a>

<!-- rumdl-disable MD033 -->
<!-- HTML for consistent rendering across limited platform parsers -->
[<img src="./assets/images/screenshots/pve-installer-hetzner-01-tool-install.png" alt="Screenshot: Installing the CLI with pipx in Hetzner rescue" height="128" />](./assets/images/screenshots/pve-installer-hetzner-01-tool-install.png)
&#160;
[<img src="./assets/images/screenshots/pve-installer-hetzner-02-wizard.png" alt="Screenshot: Entering the host details and root SSH public key in the wizard" height="128" />](./assets/images/screenshots/pve-installer-hetzner-02-wizard.png)
&#160;
[<img src="./assets/images/screenshots/pve-installer-hetzner-03-summary.png" alt="Screenshot: Reviewing the boot mode, disk health and network before installation" height="128" />](./assets/images/screenshots/pve-installer-hetzner-03-summary.png)
&#160;
[<img src="./assets/images/screenshots/pve-installer-hetzner-04-wizard-disk-selection.png" alt="Screenshot: Selecting the installation disks in mirror order" height="128" />](./assets/images/screenshots/pve-installer-hetzner-04-wizard-disk-selection.png)
&#160;
[<img src="./assets/images/screenshots/pve-installer-hetzner-05-webui-access.png" alt="Screenshot: Choosing direct HTTPS, an allowlist or an SSH tunnel for web access" height="128" />](./assets/images/screenshots/pve-installer-hetzner-05-webui-access.png)
<!-- rumdl-enable MD033 -->

## Installation<a id="installation"></a>

The CLI runs as root in Hetzner's rescue system (Debian 13 (Trixie) or newer).
Activate **Linux 64-bit** rescue in Hetzner Robot, reboot the server and connect
with `ssh -t root@SERVER_IP`. Install the CLI in rescue using Debian's pipx.

```sh
apt-get update && apt-get install -y pipx
PIPX_BIN_DIR=/usr/local/bin pipx install 'pve-install-hetzner'
pve-install-hetzner --version
```

The CLI requires Python 3.12 or later. The Debian 13 rescue image we tested
included Python 3.13 and offered pipx through APT. For an unpublished build, see
[testing a local wheel](./DEVELOPMENT.md#wheel-tests).

Please check that the server meets the requirements:

- **Host and network.** Use an x86-64 server with KVM enabled, a physical
  public uplink and a primary IPv4 address. Additional physical NICs can be
  pinned by MAC address. Keep Secure Boot disabled so Robot rescue
  remains available.
- **Target disks.** Choose writable whole disks of at least 16 GiB that meet
  the [layout requirements](#storage). Native 4K-sector disks require a UEFI
  target. Mounted partitions, active swap or other block devices using a disk
  prevent exclusive access in rescue.

## Usage<a id="usage"></a>

### From rescue to first login<a id="quick-start"></a>

1. [Install the CLI in rescue](#installation) and run `pve-install-hetzner` in
   an SSH terminal. Use `tmux` if the connection is unreliable.

2. Choose a [network design](#network-designs). Review the selected disks in
   order, their serial numbers, the boot mode and the management address. Supply
   your workstation's public SSH key for root access to the installed host.

3. Set the root password and type the displayed `ERASE` phrase.
   **Confirming authorizes overwriting the selected disks.**

4. When installation succeeds, run `systemctl reboot`. Open the URL printed by
   the installer and sign in as `root@pam` with the password you set. See
   [web access](#network-repositories) for direct HTTPS and SSH tunnels, or
   [troubleshooting](#installation-stopped) if SSH reports a changed host key.

### Network designs<a id="network-designs"></a>

|                        |               PVE gateway, flat network (default)                | Firewall gateway, optional subnetting |
| ---------------------- | ---------------------------------------------------------------- | ------------------------------------- |
| Attach workload VMs to | `vmbr0`                                                          | `lan0`, or another workload VNet      |
| Guest IPv4 gateway     | PVE at `192.168.200.1/24`. Set guest addresses and DNS manually. | The firewall VM's LAN address. Configure LAN addressing and DHCP on the appliance. |
| Incoming services      | Publish individual guest services on PVE.                        | PVE keeps management traffic and forwards other incoming IPv4 connections to the appliance. Publish services there. |

#### PVE gateway, flat network<a id="pve-gateway"></a>

```mermaid
flowchart TD
    H["Hetzner Upstream"] --- U["nic0 · hetzwan0"]
    U --- P["PVE Host OS · SSH and web UI"]
    P --- B["vmbr0 · 192.168.200.1/24 (default)"]
    B --- V["Workload VMs · 192.168.200.X/24"]@{ "shape": "procs" }

    NOTE["You can change the guest subnet in the installer."]
    style NOTE fill:transparent,stroke:#888,stroke-dasharray:5 5
```

The guest subnet defaults to `192.168.200.0/24`. To change it, use the wizard or
set `network.guest-subnet` in the answer file. PVE masquerades outbound guest
IPv4 traffic. With guest IPv6 enabled, PVE advertises the routed /64 on the
guest bridge for automatic addressing. By default, the host filters incoming
connections to guests in both address families.

#### Firewall gateway, optional subnetting<a id="firewall-gateway"></a>

```mermaid
flowchart TD
    H["Hetzner Upstream"] --- U["nic0 · hetzwan0"]
    U --- P["PVE Host OS · SSH and web UI"]
    P --- T["fw0wan · 192.168.199.1/30"]
    T --- F{"Firewall VM · WAN 192.168.199.2/30"}

    F --- L0[lan0] --- V0["Workload VMs · 192.168.200.X/24"]@{ "shape": "procs" }
    F -. optional .- L1[lan1] --- V1["Workload VMs · 192.168.201.X/24"]@{ "shape": "procs" }
    F -. optional .- LN[lanN] --- VN["Workload VMs · 192.168.20N.X/24"]@{ "shape": "procs" }

    NOTE["Choose the transit subnet in the installer<br/>and the workload subnets on the firewall VM."]
    style NOTE fill:transparent,stroke:#888,stroke-dasharray:5 5
```

The installer creates an isolated transit network for a firewall VM, such as
OPNsense or another virtual appliance. Create the VM, attach its WAN to `fw0wan`
and select DHCP.

The transit subnet defaults to `192.168.199.0/30`. PVE uses `192.168.199.1`, and
Proxmox SDN leases `192.168.199.2` to the firewall WAN. To use another private
/30, select it in the wizard or set `network.firewall.transit-subnet` in the
answer file. Allow private IPv4 addresses on the firewall WAN.

Attach the firewall VM's LAN interface to `lan0` and choose the workload subnets
on the appliance. The diagram uses `192.168.200.0/24` for `lan0` and
`192.168.201.0/24` for `lan1`. Give each LAN a subnet that does not overlap the
transit subnet or another LAN. PVE masquerades the transit address, so enable
outbound IPv4 NAT on the appliance for private workloads. Proxmox classifies SDN
IPAM and DHCP as technology previews.

PVE retains TCP 22 and 8006, IPv4 echo requests and required control traffic by
default. Web access still follows `access.web`. With guest IPv6 enabled,
configure `fe80::2/64` on the appliance WAN and use `fe80::1` on that link as
its IPv6 gateway. PVE routes your selected service addresses or prefixes to it.
Management remains reachable while the appliance is offline.
[Proxmox SDN and DHCP](https://pve.proxmox.com/pve-docs/chapter-pvesdn.html#pvesdn_config_dhcp)

### Scripted installation<a id="automation"></a>

Use a `pve-install-hetzner` answer file to share settings across servers.
Save this partial example as `fleet.toml` in rescue and put your workstation's
public SSH key in `keys/admin.pub` beside it. Relative file paths resolve from
the directory containing the TOML file.

Replace the example administration addresses with the public source addresses
that the installed server will see from your network or VPN.

```toml
schema-version = 3

[host]
email = "ops@example.org"
timezone = "Europe/Berlin"

[access]
ssh-public-key-file = "keys/admin.pub"
web = "allowlist"
web-allow-from = ["198.51.100.24", "2001:db8:1234::/48"]

[storage]
layout = "zfs-mirror"

[network]
gateway = "pve"
guest-subnet = "192.168.200.0/24"
```

For a firewall VM, replace the `[network]` table in that file. This example
keeps public IPv6 on the PVE host and reserves TCP 22 and 8006 for management.

```toml
[network]
gateway = "firewall-vm"
ipv6 = "host-only"

[network.firewall]
zone = "zone0"
wan-vnet = "fw0wan"
transit-subnet = "192.168.199.0/30"
host-tcp-ports = [22, 8006]
host-ping = true
```

Use `pve-install-hetzner plan --answer-file fleet.toml` for a preview. To keep
the reviewed settings for one server, choose a separate output file. On a
terminal, enter the missing hostname and choose the disks in order. The guide
prompts for missing required values individually, groups optional settings and
lets you edit supplied values during review.

```sh
pve-install-hetzner plan --answer-file fleet.toml --save-answer-file pve01.toml
```

Check disk serial numbers, firmware, MAC addresses and routes. `plan` installs
any missing preview tools in the live rescue system and only inspects the
server's disks. Save the answer file in rescue, for example under `/root`.
It contains the reviewed settings and any credential references. Only
`install` reads the root credential. Install from the reviewed file when ready.

```sh
pve-install-hetzner install --answer-file pve01.toml
```

Use `schema-version = 3` for new files. Schema 2 keeps the public bridge
`wanbr01` and private bridge `vmbr0`. Schema 1 and unversioned files keep public
`vmbr0` and private `vmbr1`. These older schemas retain their `192.168.20.0/24`
default and optional static `guest-ipv6` subnet. Saving reviewed legacy settings
writes schema 2 with explicit bridge names.

- **Host** (`[host]`) holds `fqdn`, `email` and `timezone`.
- **Access** (`[access]`) takes either `ssh-public-key` or
  `ssh-public-key-file`. Use `root-password-hash-file` or `root-password-file`
  for the root credential. Set `web` and, for the `allowlist` mode,
  `web-allow-from` for [web access](#network-repositories).
- **Storage** (`[storage]`) takes a `layout` and an ordered `disks` array of
  whole-disk paths. Prefer the stable names under `/dev/disk/by-id/`.
- **Installation** (`[installation]`) holds `target-firmware`, `repository`
  and an optional local `iso` path.
- **Network** (`[network]`) sets `gateway`, `ipv6`, the physical `uplink-name`
  (default `nic0`), `uplink-bridge` (default `hetzwan0`) and `guest-bridge`
  (default `vmbr0` or `lan0`). Set `guest-subnet` for the flat network. Ordinary
  bridge names allow up to ten ASCII letters, digits or underscores and must
  start with a letter. Map additional ports by MAC in `[network.nic-pins]`.
  Public addresses, gateways and the uplink MAC come from rescue.
- **Firewall network** (`[network.firewall]`) sets the SDN resources and IPv4
  management exceptions shown above. Pick distinct zone and VNet names of two to
  eight ASCII letters or digits starting with a letter. With
  `ipv6 = "host-and-guests"`, supply `routed-ipv6` as an array of public service
  addresses or prefixes routed to this server. Exclude PVE's own address.

For an unattended installation, set `root-password-hash-file` in the existing
`[access]` table to the path of a file containing one Linux crypt hash, such
as a SHA-512 crypt or yescrypt hash. Alternatively, set `root-password-file`
to the path of a one-line plaintext password. Keep the credential file
readable only by root. Either credential reference accepts `"-"` for standard
input. Passwords and hashes belong in the credential source.

**Passing `--unattended` explicitly authorizes erasure without a terminal
prompt for this invocation.** Supply a complete node file with the ordered
disks and one credential reference.

```sh
pve-install-hetzner install --answer-file pve01.toml --unattended
```

An unattended installation leaves the machine in rescue until you reboot it.

Both commands install missing Debian packages for SSH key validation and
hardware discovery. After review, `install` adds the tools needed for the
selected installation and boot checks. It uses OpenSSL for a plaintext root
password. If package setup is interrupted or reaches its 30-minute limit, the
active package operation finishes before the installer exits.

## Storage layouts<a id="storage"></a>

In `[storage]`, set `layout` and list whole-disk paths in the `disks` array in
the intended order.

|         Layout         |        Disks        | Installed storage |
| ---------------------- | ------------------- | ----------------- |
| `zfs-mirror` (default) | 2 or more           | ZFS mirror. Each member holds a complete copy. |
| `zfs-single`           | 1                   | Single-device ZFS pool. |
| `ext4` or `xfs`        | 1                   | ext4 or XFS root filesystem on LVM. |
| `zfs-stripe`           | 2 or more           | ZFS stripes data across the selected disks. Failure of any member loses the pool. |
| `zfs-raid10`           | Even count, 4 to 26 | ZFS stripes data across mirrored pairs. Consecutive entries in `storage.disks` form a pair. |
| `zfs-raidz1`           | 3 or more           | ZFS RAIDZ with single parity. |
| `zfs-raidz2`           | 4 or more           | ZFS RAIDZ with double parity. |
| `zfs-raidz3`           | 5 or more           | ZFS RAIDZ with triple parity. |

All selected disks must have the same logical sector size. For mirrors and
RAIDZ, each disk's capacity must be within 10% of the first disk's capacity.
For RAID10 this tolerance applies within each mirrored pair. The native LVM
layouts name their volume group `pve`. First boot with a second attached
volume group named `pve` has no test coverage.
See [how to test a storage layout](./DEVELOPMENT.md#vm-boot).

## Disk firmware and Secure Boot<a id="firmware"></a>

`installation.target-firmware` selects the bootloader installed on the target
disks. The default is `auto`. Both `plan` and `install` show how rescue
started and which boot mode the installed disks require.

| Rescue started in | `auto` (default) | `bios` | `uefi` |
| ----------------- | ---------------- | ------ | ------ |
| Legacy BIOS       | BIOS             | BIOS   | UEFI   |
| UEFI              | UEFI             | BIOS   | UEFI   |

For example, if rescue used legacy PXE and you intend to boot the disks with
UEFI, set `target-firmware = "uefi"` in `[installation]`. Before installing,
confirm the server is configured to boot its disks in the selected mode.
A BIOS target requires legacy boot support (CSM on UEFI
hardware). Some Hetzner models support UEFI only.
[Hetzner UEFI guide](https://docs.hetzner.com/robot/dedicated-server/operating-systems/uefi/)

**Keep Secure Boot disabled for a UEFI target.** Hetzner documents that enabling
it prevents Robot rescue from starting. Use the standard Proxmox boot chain
with Secure Boot off. The UEFI installation uses
temporary EFI variables and checks the fallback loader at `EFI/BOOT/BOOTX64.EFI`
on each disk. Physical firmware decides whether to list these disks
automatically. A Secure Boot deployment would require a verified signed boot
chain on each member.
[Hetzner Secure Boot guidance](https://docs.hetzner.com/robot/dedicated-server/operating-systems/uefi/#secure-boot-support)

If UEFI rescue reports Secure Boot **enabled**, both commands report a blocked
installation and exit unsuccessfully. If EFI variables are unreadable, the plan
reports **unknown**. Legacy BIOS rescue cannot observe the UEFI setting.
In either case, check the setting in firmware before booting a UEFI target.

For a BIOS target, the installer checks the MBR bootstrap, the GPT BIOS boot
partition and the GRUB configuration on each disk. In both modes it reads the
ZFS boot entries back and checks that they select the installed pool's GUID.
For LVM targets it reads the installed filesystem, GRUB configuration, kernel
and initramfs directly from the selected disk.

## Network and repository settings<a id="network-repositories"></a>

|      Setting      | Installed configuration |
| ----------------- | ----------------------- |
| Public uplink     | The physical NIC carrying the rescue IPv4 default route is pinned by MAC to `nic0`. The public bridge (`hetzwan0` by default) carries the main IPv4 as a /32, a host route to the gateway and an optional global IPv6 address. Upstream DNS comes from rescue. |
| Web interface     | Set `access.web` to `public` (default), `ssh-tunnel` or `allowlist`. Public and allowlist modes listen on host addresses on TCP 8006. Tunnel mode listens on `127.0.0.1`. The SPICE proxy stays on loopback in all modes. |
| Additional NICs   | In `[network.nic-pins]`, use one entry per spare physical port, such as `"02:00:00:00:00:02" = "nic1"`. Unmapped ports retain their normal names. Only the physical uplink joins the public bridge. |
| Package updates   | The default enables the signed `pve-no-subscription` repository. Set `repository = "enterprise"` in `[installation]` with a Proxmox subscription. Debian's installed sources are preserved. |
| Storage using RPC | The installer masks `rpcbind.service` and `rpcbind.socket`. Unmask both units if your storage requires rpcbind. |

|  `network.ipv6`   |        PVE host        | Workloads |
| ----------------- | ---------------------- | --------- |
| `off`             | IPv4 management        | IPv4 only on routed paths |
| `host-only`       | Public IPv6 management | IPv6 forwarding blocked |
| `host-and-guests` | Public IPv6 management | Flat network: SLAAC on the routed /64. Firewall gateway: service addresses and prefixes routed through the appliance. |

The installer defaults to `host-only` when rescue has usable public IPv6, or
`off` otherwise. Link-local IPv6 still works between guests on the same LAN.
Each workload LAN using SLAAC needs its own routed /64.
[Hetzner IPv6 routing](https://docs.hetzner.com/robot/dedicated-server/ip/additional-ip-adresses/)

With the firewall gateway, `host-tcp-ports` applies to the host's public IPv4
address. Retain TCP 22 for SSH and TCP 8006 for direct HTTPS over IPv4. IPv6
management uses the host's own address.

In allowlist mode, put at least one numeric IPv4 or IPv6 address or CIDR
network in `access.web-allow-from`. Use the network address for each CIDR.
Omit this field in the other modes. The installer sets native pveproxy
`POLICY=deny` and
`ALLOW_FROM` to those sources plus IPv4 and IPv6 loopback. Other connections
to the web UI and API are rejected before TLS. SSH stays reachable according
to your existing host and Hetzner firewall rules. An SSH tunnel from a host
with SSH access can still reach the loopback endpoint.

For direct HTTPS, open `https://SERVER_IP:8006/` from your workstation. If you
filter incoming traffic, allow TCP 8006 from your administration network. For
tunnel access, use the private key matching the public key you supplied during
installation. Leave this command running and open <https://localhost:8006/>.

```sh
ssh -i ~/.ssh/your-private-key -N -L 127.0.0.1:8006:127.0.0.1:8006 root@SERVER_IP
```

When restoring VMs or containers, match each guest NIC to the bridge role shown
in the installation plan. Attaching guests to the public bridge puts their MACs
on the provider network and requires the corresponding Hetzner IP/MAC
configuration. For guest filtering on schema 3 nodes, use the Proxmox nftables
backend selected at first boot. Its rules run alongside the installer's
forwarding table. On a remotely managed node, allow your administration source
to reach SSH before enabling a default drop policy.
[Hetzner networking](https://docs.hetzner.com/robot/dedicated-server/network/net-config-debian-ubuntu/)
· [Proxmox firewall](https://pve.proxmox.com/pve-docs/chapter-pve-firewall.html)

## Compatibility<a id="compatibility"></a>

By default, the packaged installer downloads the Proxmox VE 9.3-1 ISO. The 9.3-1
and 9.2-1 images have passed BIOS and UEFI boot tests. Both gateway designs have
been tested on PVE 9.2 and 9.3. The installer also recognizes the 9.1-1 image by
checksum. That image remains untested. It recognizes the 9.0-1 checksum and
stops before preparing that ISO. The native installer gained the interface-name
pinning feature this tool requires in 9.1-1.
[Proxmox answer-file format changes](https://pve.proxmox.com/wiki/Automated_Installation#Answer_file_format_changes)

To use local amd64 installation media, set `iso` to its path in
`[installation]`. Both commands verify the local file by SHA-256
before preparing the installation media or writing to disks. You can rename
the ISO.

To use a fleet mirror, set `PVE_INSTALL_HETZNER_ISO_BASE_URL` to the HTTPS
directory containing the official ISOs under their original filenames. Use
the same environment for preview and installation.

```sh
export PVE_INSTALL_HETZNER_ISO_BASE_URL='https://mirror.example.org/proxmox/iso/'
pve-install-hetzner plan --answer-file node.toml
pve-install-hetzner install --answer-file node.toml
```

`plan` shows the full download URL. `install` fetches that ISO and verifies
the built-in SHA-256 for the selected release before erasing disks. A failed
download or checksum stops installation. A local `installation.iso` takes
precedence. Use a directory URL without credentials, a query or a fragment.

The earlier standalone installer was tested with Proxmox VE 8.2-1 in Debian 12
rescue VMs.

The installer translates the reviewed settings into the native Proxmox answer
file for the ISO's serial installer and pre-network first-boot service. The
repository also pins the rescue APT signing key.
[Proxmox automated installation](https://pve.proxmox.com/wiki/Automated_Installation)
· [Official ISO and checksums](https://enterprise.proxmox.com/iso/)

## Verification and recovery<a id="recovery"></a>

### Post-boot checks<a id="post-boot"></a>

Run these commands on the installed node in an SSH session
(`ssh root@SERVER_IP` from your workstation) or in the Proxmox web shell.

```sh
pveversion
if test -d /sys/firmware/efi; then echo UEFI; else echo BIOS; fi
findmnt -n -o SOURCE,FSTYPE /
ip -br address
ip route
ip -6 route
ss -lnt
systemctl --failed
apt-get update
```

On a healthy installation, expect these results.

- The firmware check prints `BIOS` or `UEFI` to match the selected disk boot
  mode.
- For a ZFS root, `zpool status -P rpool` shows the selected layout with all
  intended members `ONLINE`. Use `proxmox-boot-tool status` to list the boot
  partitions and `lsblk -o NAME,MODEL,SERIAL,UUID` to match them to disks.
- For an LVM root, `findmnt` shows the chosen filesystem on
  `/dev/mapper/pve-root`. Run `lvs -o vg_name,lv_name,devices` to check its
  backing disk.
- `ss -lnt` shows a wildcard listener on port 8006 for public or allowlisted
  HTTPS, or `127.0.0.1:8006` for SSH tunnel access. For an allowlist, check
  that HTTPS works from an allowed source and that another source is rejected.

### Troubleshooting<a id="troubleshooting"></a>

#### Installation stopped or the node is unreachable<a id="installation-stopped"></a>

- **The installer stopped.** Check the error in the rescue terminal. If
  `install` printed a serial log path (`/root/pve-console-*.log`), inspect that
  file before rebooting. A fresh installation overwrites the selected disks.
  Check the selection again before retrying.
- **SSH reports a changed host key.** Rescue and the installed host have
  different keys. Verify the installed host fingerprint from the Hetzner remote
  console with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` before
  accepting it.
- **Proxmox booted, but SSH is unreachable.** From the Hetzner KVM console, run
  `journalctl -b -u proxmox-first-boot-network-pre -u networking`. Compare the
  MAC address of the pinned uplink and the routes on the public bridge with
  the installation plan.
- **The guest bridge has no router advertisements, or the firewall WAN gets no
  lease.** Check `journalctl -b -u pve-install-hetzner-gateway`. First boot
  installs `radvd` or `dnsmasq` when needed, so the node needs working DNS and
  package repositories. After fixing the cause, run
  `systemctl restart pve-install-hetzner-gateway`. Check `radvd` for the flat
  network or `dnsmasq@zone0` for the firewall gateway.
- **First boot reports a ZFS root-pool error.** The hook writes the network
  and access settings before it pins the pool GUID for future kernel updates.
  Inspect `journalctl -b -u proxmox-first-boot-network-pre`. Once you have
  corrected the reported cause, run
  `systemctl restart proxmox-first-boot-network-pre.service`.
- **Another OS booted.** Use the firmware's one-time boot menu to select an
  installation disk in the [planned firmware mode](#firmware).
- **The mirror is missing from the boot menu.** Check the firmware mode on the
  KVM console. For UEFI, confirm Secure Boot is disabled and follow the
  [UEFI boot entry instructions](#missing-uefi-entries).

To return to rescue, activate it again in Robot and reset the server. Save any
rescue logs you need before rebooting. Files in rescue are temporary.

#### The boot prompt reports two matching pools<a id="matching-pools"></a>

On a server with two pools named `rpool`, an initramfs error saying
`more than one matching pool` can come from an older disk's bootloader.
At the prompt, `uname -r` and `cat /proc/cmdline` show which kernel and root
argument actually started. Compare them with the new install's kernel and
numeric pool GUID. In the one-time boot menu, select each target disk by model
and port. Once both boot, put the two target disks first in the firmware's
local disk order and keep Hetzner network boot first overall. On the Fujitsu
D3401-H2 the local order is under **Boot → Hard Disk Drive BBS Priorities**.

#### The mirror disks are missing from the UEFI boot menu<a id="missing-uefi-entries"></a>

If a UEFI-only boot menu lists network boot but neither installed disk,
boot **Linux rescue itself in UEFI mode**. On the tested D3401-H2, native
UEFI network boot used **Advanced → Network Stack Configuration → IPv4 PXE
Support** with the network stack enabled and **Launch CSM** disabled. Keep
Secure Boot disabled. Check `/sys/firmware/efi` exists in rescue
and identify each mirror disk by its serial number. On this installer's GPT
layout, partition 2 on each disk is the EFI System Partition. Inspect existing
firmware entries with `efibootmgr -v` and register each missing disk, using
its actual whole-disk path in place of the examples.

```sh
efibootmgr --create-only --disk /dev/disk/by-id/ata-FIRST_DISK_SERIAL \
    --part 2 --label 'Proxmox mirror A' --loader '\EFI\BOOT\BOOTX64.EFI'
efibootmgr --create-only --disk /dev/disk/by-id/ata-SECOND_DISK_SERIAL \
    --part 2 --label 'Proxmox mirror B' --loader '\EFI\BOOT\BOOTX64.EFI'
efibootmgr -v
```

Match each entry's GPT partition UUID against `lsblk -o NAME,SERIAL,PARTUUID`.
Use `efibootmgr --bootorder` with **this server's** entry numbers, ordered
with IPv4 PXE first, then both mirror entries. Preserve any other entries you
still want available. Use `efibootmgr --bootnext` with one entry number to
test a particular disk for one boot. After reboot, check `efibootmgr -v` again.
On the tested Fujitsu, the firmware grouped the network entries together.
`bootctl status` identifies the EFI partition that loaded systemd-boot.
[Debian efibootmgr manual](https://manpages.debian.org/efibootmgr.8)

## FAQ<a id="faq"></a>

### How do I choose the private IPv4 subnets during installation?<a id="choose-subnets"></a>

Choose the gateway design first. Under **Installation settings**, edit the
field for that design, or set it in your [answer file](#automation).

|            Network            |           Wizard field           |           Answer-file setting            | Default |
| ----------------------------- | -------------------------------- | ---------------------------------------- | ------- |
| PVE gateway: guest LAN        | **Guest IPv4 subnet**            | `guest-subnet` in `[network]`            | `192.168.200.0/24` |
| Firewall gateway: WAN transit | **Firewall transit IPv4 subnet** | `transit-subnet` in `[network.firewall]` | `192.168.199.0/30` |

Enter the network address with its prefix length. PVE takes the first usable
address. The firewall transit needs a private /30, and the firewall WAN gets
the second usable address by DHCP. Choose each workload LAN's subnet on the
firewall VM when you configure it. Pick ranges that do not overlap each other
or networks you reach over a VPN.

### How do I change a private IPv4 subnet after installation?<a id="change-subnets"></a>

An answer file applies at installation time. On a running server, change the
network where its gateway lives.

- **PVE gateway, guest LAN.** On PVE, change the guest bridge's IPv4 address
  and prefix in `/etc/network/interfaces`. For example, use `192.168.210.1/24`
  on `vmbr0` for the subnet `192.168.210.0/24`. For schema 3, replace the
  old subnet in `/etc/pve-install-hetzner/gateway.nft` and update any guest
  addresses in `publish-ipv4.nft`, then
  [check and load the nftables rules](#publish-service).
  On schema 1 or 2 installations, update the IPv4 NAT rules in
  `/etc/network/interfaces`. Reload the interfaces with `ifreload -a` and
  update guests' addresses and default gateways.
- **Firewall gateway, workload LAN.** Change the LAN interface address, DHCP
  range and any address-specific rules on the firewall VM. Renew guest leases
  and update statically configured guests. The same PVE VNet (such as `lan0`)
  still connects those VMs.
- **Firewall gateway, WAN transit.** Schedule a brief outage for the firewall.
  In **Datacenter → SDN**, remove the old WAN IP mapping in **IPAM** and
  replace the subnet on `fw0wan` under **VNets**. For `192.168.198.0/30`,
  set the gateway to `192.168.198.1` and both DHCP range endpoints to
  `192.168.198.2`. Keep SDN's **SNAT** disabled. Apply the SDN changes and
  map the firewall WAN MAC to the new lease in IPAM. In
  `/etc/pve-install-hetzner/gateway.nft`, replace each occurrence of the old
  WAN address with the new one. Check and load the rules, then renew
  the appliance's WAN lease. Verify outbound access from a workload and test
  any published service from outside.
  [Proxmox IP address management](https://pve.proxmox.com/pve-docs/chapter-pvesdn.html#pvesdn_ipam_plugin_pveipam)

### How do I expose a VM to the internet?<a id="publish-service"></a>

**PVE gateway.** Give the workload a stable address. For HTTPS over IPv4, point
its DNS `A` record at the host's public address. On PVE, add a DNAT rule to
`/etc/pve-install-hetzner/publish-ipv4.nft`, substituting your addresses and
bridge name. The forwarding policy permits connections published this way.

```nft
iifname "hetzwan0" ip daddr 203.0.113.7 tcp dport 443 dnat ip to 192.168.200.10:443
```

For HTTPS over IPv6, enable `host-and-guests`, point the `AAAA` record at the
guest's public address and allow TCP 443 to that address in
`/etc/pve-install-hetzner/publish-ipv6.nft`.

```nft
iifname "hetzwan0" oifname "vmbr0" ip6 daddr 2001:db8:1::10 tcp dport 443 accept
```

Check and load the installer table on PVE. Allow the port in any upstream and
guest firewall rules, then test from outside the server.

```sh
nft -c -f /etc/pve-install-hetzner/gateway.nft && nft -f /etc/pve-install-hetzner/gateway.nft
```

**Firewall gateway.** Point the `A` record at the host's public IPv4 address. On
the appliance, forward TCP 443 to the workload, or run a reverse proxy that
serves the application. For IPv6, point `AAAA` at a routed service address.
Allow HTTPS to the guest that owns it, or assign it to the reverse proxy.

### How do I add a workload subnet?<a id="workload-subnets"></a>

Use the firewall gateway. For example, configure `192.168.200.1/24` on the
appliance's `lan0` interface. To add `192.168.201.0/24`:

1. In **Datacenter → SDN**, create VNet `lan1` in `zone0` and apply the change.
2. Add a NIC on `lan1` to the firewall VM. Assign it `192.168.201.1/24` in the
   appliance and configure DHCP and inter-LAN rules there.
3. Attach workloads for the new subnet to `lan1`. PVE needs no address on either
   workload LAN.

## Contributing<a id="contributing"></a>

See the [contribution guide](./CONTRIBUTING.md) to report issues or submit
changes. To report a vulnerability privately, follow the
[security policy](./SECURITY.md).

## Licensing, copyright<a id="licensing-copyright"></a>

<!--REUSE-IgnoreStart-->
<!-- should match SPDX-PackageSupplier -->
Copyright (c) 2024-2026, foundata GmbH <https://foundata.com>

This project is licensed under the GNU General Public License v3.0 or later
(SPDX-License-Identifier: `GPL-3.0-or-later`), see
[`LICENSES/GPL-3.0-or-later.txt`](./LICENSES/GPL-3.0-or-later.txt)
for the full text.

The [`REUSE.toml`](./REUSE.toml) file provides detailed licensing and copyright
information in a human- and machine-readable format. This includes parts that
may be subject to different licensing or usage terms, such as third-party
components. The repository conforms to the
[REUSE specification](https://reuse.software/spec/). You can use
[`reuse spdx`](https://reuse.readthedocs.io/en/latest/readme.html#cli) to create
an
[SPDX software bill of materials (SBOM)](https://en.wikipedia.org/wiki/Software_Package_Data_Exchange).
<!--REUSE-IgnoreEnd-->

[![REUSE status](https://api.reuse.software/badge/github.com/foundata/proxmox-pve-installer-hetzner)](https://api.reuse.software/info/github.com/foundata/proxmox-pve-installer-hetzner)


### Trademarks<a id="trademarks"></a>

Third-party trademarks used in this repository:

- Debian® is a trademark of Software in the Public Interest, Inc., registered in
  Germany and the United States.
- Hetzner® is a trademark of Hetzner Online GmbH, registered in the European
  Union.
- Linux® is a trademark of Linus Torvalds, registered in Germany, the European
  Union and the United States.
- Proxmox® is a trademark of Proxmox Server Solutions GmbH, registered in
  Germany and the United States.

Their use here is purely descriptive and does not imply any affiliation with or
endorsement by the trademark holders.

Own and licensed trademarks used in this repository:

- foundata® is a trademark of [IPAM GmbH](https://ipam-services.com/),
  registered in Germany and the European Union, licensed to
  [foundata GmbH](https://foundata.com/).


## Author information<a id="author-information"></a>

This [project](https://foundata.com/en/projects/) was created and is maintained
by [foundata](https://foundata.com/).

`proxmox-pve-installer-hetzner` is *not* associated with Proxmox Server
Solutions GmbH nor the official
[Proxmox Virtual Environment (PVE)](https://www.proxmox.com/en/proxmox-virtual-environment/overview)
project.
