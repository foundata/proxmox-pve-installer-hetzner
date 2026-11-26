# Proxmox VE installer for Hetzner dedicated servers

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

**Install a standalone Proxmox VE node on a two-disk ZFS boot mirror from the
Hetzner Linux rescue system.**

Run
[`pve-install-hetzner`](https://foundata.com/en/projects/proxmox-pve-installer-hetzner/)
over SSH. Use `plan` to preview the disks, firmware and network. When you
confirm the disk names, `install` erases both selected drives.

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
- [Installation](#installation)
- [Usage](#usage)
  - [From rescue to first login](#quick-start)
- [Disk firmware and Secure Boot](#firmware)
- [Network and repository settings](#network-repositories)
- [Compatibility](#compatibility)
- [Verification and recovery](#recovery)
  - [Post-boot checks](#post-boot)
  - [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [Licensing, copyright](#licensing-copyright)
  - [Trademarks](#trademarks)
- [Author information](#author-information)

## Features<a id="features"></a>

- Run the official Proxmox VE ISO under KVM with both selected disks passed
  through to the installer.
- Choose BIOS or UEFI for the disks independently of how rescue booted. Both
  disks' boot entries select the new ZFS pool by GUID, so another drive can hold
  a pool with the same name.
- Configure the public uplink, private guest network, package sources and
  management access before networking starts on the first physical boot.

## Installation<a id="installation"></a>

The CLI runs as root in Hetzner's Debian 13 rescue system. Before rebooting,
check that the server meets these requirements.

- **Host and network.** Use an x86-64 server with KVM enabled, a single physical
  uplink and a primary IPv4 address. Keep Secure Boot disabled so Robot rescue
  remains available.
- **Mirror disks.** Choose two distinct writable whole disks, each at least 16
  GiB, with matching logical sector sizes. Rescue needs exclusive access to both
  disks. Mounted partitions, active swap or other block devices using either
  disk will prevent installation.
- **Workspace and memory.** Once the source ISO is present, the rescue
  filesystem containing `/root` must still have at least twice the ISO size plus
  1 GiB free. QEMU needs 8 GiB of available RAM after ISO preparation.

Activate **Linux 64-bit** rescue in Hetzner Robot, reboot the server and connect
with `ssh -t root@SERVER_IP`. Install the CLI in rescue using Debian's pipx.

```sh
apt-get update && apt-get install -y pipx
PIPX_BIN_DIR=/usr/local/bin pipx install 'pve-install-hetzner'
pve-install-hetzner --version
```

If rescue already has uv, use
`UV_TOOL_BIN_DIR=/usr/local/bin uv tool install 'pve-install-hetzner'`. The CLI
requires Python 3.12 or later. The Debian 13 rescue image we tested included
Python 3.13 and offered pipx through APT. For an unpublished build, see
[testing a local wheel](./DEVELOPMENT.md#wheel-tests).

## Usage<a id="usage"></a>

### From rescue to first login<a id="quick-start"></a>

After [installing the CLI in rescue](#installation), keep the rescue SSH session
open for these steps.

1. In rescue, identify the two whole disks by model and serial number. Compare
   their logical sector sizes (`LOG-SEC`) and note their paths under
   `/dev/disk/by-id/`. The smaller disk limits the mirror's capacity. Check the
   boot order if the server contains another operating system.

   ```sh
   lsblk -o NAME,TYPE,SIZE,MODEL,SERIAL,LOG-SEC,FSTYPE,LABEL,MOUNTPOINTS
   ls -l /dev/disk/by-id/
   ```

2. Create the following `pve-install-hetzner` answer file as `pve01.toml` in
   rescue. Enter the node's final hostname and notification email, and replace
   both disk identifiers with the whole disks you intend to erase. Put your
   workstation's public SSH key in `/root/admin.pub`.

   ```toml
   schema-version = 1

   [host]
   fqdn = "pve01.example.org"
   email = "ops@example.org"
   timezone = "Europe/Berlin"

   [access]
   ssh-public-key-file = "/root/admin.pub"

   [storage]
   disks = [
     "/dev/disk/by-id/ata-FIRST_DISK_SERIAL",
     "/dev/disk/by-id/ata-SECOND_DISK_SERIAL",
   ]

   [installation]
   target-firmware = "auto"
   ```

   To paste the OpenSSH public key directly into the file, replace
   `ssh-public-key-file` with `ssh-public-key` and its full public key line.

   Run `plan` to inspect disk identities, firmware, uplink and guest routing.
   Set `target-firmware` to `bios` or `uefi` if the disks must boot in a
   different mode from rescue.
   If SSH is unreliable, use a persistent terminal such as `tmux`.

   ```sh
   pve-install-hetzner plan --answer-file pve01.toml
   ```

   Match both serial numbers in the plan to the drives from step 1. Check
   `Disk boot mode` against the mode you intend to use, then review the uplink
   MAC, addresses, gateway and guest bridge.

   If the plan prints **`Installation blocked`**, stop here. To clear the Secure
   Boot warning, disable Secure Boot in firmware,
   [boot into rescue and install the CLI again](#installation), then repeat the
   preview.

3. Once the plan matches the intended disks, firmware and network, run the
   following command in rescue. It installs the native tools in rescue, then
   starts the installer. Enter a fresh root password for the web login and
   confirm the two disks you intend to **erase**.

   ```bash
   pve-install-hetzner prepare && pve-install-hetzner install --answer-file pve01.toml
   ```

   Follow the installation in the serial log under `/root/pve-console-*.log`.

4. Once the installer confirms success on both boot partitions, reboot with
   `systemctl reboot` and select either mirror disk in the mode printed by the
   installer. Rescue and the installed system have different SSH host keys.
   The Hetzner KVM console can display the installed fingerprint with
   `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` if SSH reports a change.

   On your workstation, open an SSH tunnel to the installed server using your
   SSH key. Replace `SERVER_IP` with the server's IP address.

   ```sh
   ssh -N -L 127.0.0.1:8006:127.0.0.1:8006 root@SERVER_IP
   ```

   Leave the tunnel open. In your workstation's browser, open
   <https://localhost:8006/> and sign in as `root@pam` with the password you
   set during installation. The PVE web and SPICE proxies listen on loopback.
   Root SSH uses public-key authentication.

## Disk firmware and Secure Boot<a id="firmware"></a>

`installation.target-firmware` selects the bootloader installed on **both**
mirror disks. The default is `auto`. Both `plan` and `install` print how rescue
started, the resolved disk mode and the mode to select on the next physical
boot.

| Rescue started in | `auto` (default) | `bios` | `uefi` |
| ----------------- | ---------------- | ------ | ------ |
| Legacy BIOS       | BIOS             | BIOS   | UEFI   |
| UEFI              | UEFI             | BIOS   | UEFI   |

For example, if rescue used legacy PXE and you intend to boot the disks with
UEFI, set `target-firmware = "uefi"` in `[installation]`. Confirm the server
supports the selected mode and use its firmware setup or one-time boot menu to
select the disk. A BIOS target requires legacy boot support (CSM on UEFI
hardware). Some Hetzner models support UEFI only.
[Hetzner UEFI guide](https://docs.hetzner.com/robot/dedicated-server/operating-systems/uefi/)

**Keep Secure Boot disabled for a UEFI target.** Hetzner documents that enabling
it prevents Robot rescue from starting. This installer supports the standard
Proxmox ZFS boot chain with Secure Boot off. The UEFI installation uses
temporary EFI variables and checks the fallback loader at `EFI/BOOT/BOOTX64.EFI`
on each disk. Physical firmware decides whether to list these disks
automatically. A Secure Boot deployment would require a verified signed boot
chain on each member.
[Hetzner Secure Boot guidance](https://docs.hetzner.com/robot/dedicated-server/operating-systems/uefi/#secure-boot-support)

If UEFI rescue reports Secure Boot **enabled**, `plan` still works and
`install` stops before erasure. If EFI variables are unreadable, the plan
reports **unknown**. Legacy BIOS rescue cannot observe the UEFI setting.
In either case, check the setting in firmware before booting a UEFI target.

For a BIOS target, the installer checks the MBR bootstrap, the GPT BIOS boot
partition and the GRUB configuration on each disk. In both modes it reads the
boot entries back and checks that they select the installed mirror's pool GUID.

## Network and repository settings<a id="network-repositories"></a>

|      Setting      | Installed configuration |
| ----------------- | ----------------------- |
| Public uplink     | The rescue NIC's MAC is pinned to `uplink0`. The host uses `vmbr0` with its main IPv4 as a /32, a host route to the gateway and an optional global IPv6 address. Upstream DNS comes from rescue. |
| Private guests    | Attach guests to `vmbr1`. The default is `192.168.20.0/24`, with gateway `192.168.20.1` and outbound IPv4 masquerading. Configure guest addresses and DNS statically. Set `network.guest-subnet` for a different RFC 1918 network. |
| Routed guest IPv6 | Set `network.guest-ipv6` to a subprefix of the server's routed allocation that excludes the host address. Assign guests addresses from that prefix and use its first host address as their gateway. Inbound IPv6 is routable. Configure guest firewall policy before exposing services. |
| Package updates   | The default enables the signed `pve-no-subscription` repository. Set `repository = "enterprise"` in `[installation]` with a Proxmox subscription. Debian's installed sources are preserved. |
| Storage using RPC | The installer masks `rpcbind.service` and `rpcbind.socket`. Unmask both units if your storage requires rpcbind. |

Use `vmbr1` for ordinary guests. Attaching guests to `vmbr0` puts their MACs on
the provider network and requires the corresponding Hetzner IP/MAC
configuration. For host or guest filtering, use the Proxmox firewall. On a
remotely managed node, allow your administration source to reach SSH before
enabling a default drop policy.
[Hetzner networking](https://docs.hetzner.com/robot/dedicated-server/network/net-config-debian-ubuntu/)
· [Proxmox firewall](https://pve.proxmox.com/pve-docs/chapter-pve-firewall.html)

## Compatibility<a id="compatibility"></a>

By default, the packaged installer downloads the Proxmox VE 9.3-1 ISO. That
image was tested in BIOS and UEFI modes. The installer also recognizes the
9.0-1, 9.1-1 and 9.2-1 images by checksum. Installation with those three images
is untested.

To use local amd64 installation media, set `iso` to its path in
`[installation]`. `plan` displays the path. `install` verifies the file
against the pinned SHA-256 digests before preparing the ISO, so you can rename
the file.

The earlier standalone installer was tested with Proxmox VE 8.2-1 in Debian 12
rescue VMs.

The installer translates the reviewed settings into the native Proxmox answer
file for the ISO's serial installer and pre-network first-boot service. The
repository also pins the rescue APT signing key.
[Proxmox automated installation](https://pve.proxmox.com/wiki/Automated_Installation)
· [Official ISO and checksums](https://enterprise.proxmox.com/iso/)

## Verification and recovery<a id="recovery"></a>

### Post-boot checks<a id="post-boot"></a>

Leave the SSH tunnel open. Run these commands on the installed node in a second
SSH session (`ssh root@SERVER_IP` from your workstation) or in the Proxmox web
shell.

```sh
pveversion
if test -d /sys/firmware/efi; then echo UEFI; else echo BIOS; fi
zpool status -P rpool
proxmox-boot-tool status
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
- `zpool status -P rpool` shows an `ONLINE` mirror with both intended disk
  members `ONLINE`.
- `proxmox-boot-tool status` lists a boot partition for each mirror disk. To
  match the reported UUIDs to the disks, run `lsblk -o NAME,MODEL,SERIAL,UUID`.
- `ss -lnt` shows the web proxy listening on `127.0.0.1:8006`.

### Troubleshooting<a id="troubleshooting"></a>

#### Installation stopped or the node is unreachable<a id="installation-stopped"></a>

- **The installer stopped.** Check the error in the rescue terminal. If
  `install` printed a serial log path (`/root/pve-console-*.log`), inspect that
  file before rebooting. Rerunning `install` asks for disk confirmation again
  and erases both drives if you confirm.
- **Proxmox booted, but SSH is unreachable.** From the Hetzner KVM console, run
  `journalctl -b -u proxmox-first-boot-network-pre -u networking`. Compare the
  MAC address of `uplink0` and the routes on `vmbr0` with the plan.
- **Another OS booted.** Use the firmware's one-time boot menu to select one of
  the two target disks in the [planned firmware mode](#firmware).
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
