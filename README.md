# Install Proxmox VE on a Hetzner dedicated server

<!--
SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
SPDX-License-Identifier: GPL-3.0-or-later
-->

## Table of contents<a id="table-of-contents"></a>

- [Install from rescue](#install-from-rescue)
- [Licensing, copyright](#licensing-copyright)
  - [Trademarks](#trademarks)
- [Author information](#author-information)

## Install from rescue<a id="install-from-rescue"></a>

Install to two disks as a ZFS mirror from the Hetzner Linux rescue system.
Copy this checkout and your SSH public key into a private directory in rescue.
The two target disks will be erased. Identify them by model and serial number
with `lsblk -d -o NAME,MODEL,SERIAL,SIZE`.

Run these commands as root in a Bash shell. Replace both disk paths, the
hostname, the notification address and the public-key path.

```bash
options=(
    --disk /dev/disk/by-id/FIRST_DISK /dev/disk/by-id/SECOND_DISK
    --fqdn pve01.example.org --email ops@example.org
    --ssh-key /root/admin.pub
)
./pve-install plan "${options[@]}"
./prepare-rescue.sh
./pve-install install "${options[@]}"
```

The installer checks the ISO against its expected SHA-256, asks for a new
root password, and prints both resolved disk paths for confirmation. When
installation finishes, boot from the mirror. Log in using the SSH public key
and tunnel the web interface with `ssh -L 8006:127.0.0.1:8006 root@SERVER_IP`.

The installer also recognizes the stable amd64 ISOs for 9.0-1, 9.1-1 and 9.2-1
by checksum. Installation with those images is untested.
[Current Proxmox ISOs](https://enterprise.proxmox.com/iso/) ·
[Proxmox ISO archive](https://archive.proxmox.com/iso/)

## Licensing, copyright<a id="licensing-copyright"></a>

<!--REUSE-IgnoreStart-->
<!-- should match SPDX-PackageSupplier -->
Copyright (c) 2024, foundata GmbH <https://foundata.com>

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


### Trademarks<a id="trademarks"></a>

Own and licensed trademarks used in this repository:

- foundata® is a trademark of [IPAM GmbH](https://ipam-services.com/),
  registered in Germany, the European Union, licensed to
  [foundata GmbH](https://foundata.com/).


## Author information<a id="author-information"></a>

This [project](https://foundata.com/en/projects/) was created and is maintained
by [foundata](https://foundata.com/).
