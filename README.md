# Install Proxmox VE on a Hetzner dedicated server

## Table of contents<a id="table-of-contents"></a>

- [Install from rescue](#install-from-rescue)
- [Licensing, copyright](#licensing-copyright)
- [Author information](#author-information)

## Install from rescue<a id="install-from-rescue"></a>

Install to two disks as a ZFS mirror from the Hetzner Linux rescue system. Copy this checkout and your SSH public key into a private directory in rescue. The two target disks will be erased. Identify them by model and serial number with `lsblk -d -o NAME,MODEL,SERIAL,SIZE`.

Run these commands as root in a Bash shell. Replace both disk paths, the hostname, the notification address and the public-key path.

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

The installer checks the ISO against its expected SHA-256, asks for a new root password, and prints both resolved disk paths for confirmation. When installation finishes, boot from the mirror. Log in using the SSH public key and tunnel the web interface with `ssh -L 8006:127.0.0.1:8006 root@SERVER_IP`.

## Licensing, copyright<a id="licensing-copyright"></a>

Copyright (c) 2024, foundata GmbH <https://foundata.com>

This project is licensed under the [GNU General Public License v3.0](https://www.gnu.org/licenses/gpl-3.0.html) or later. See [`LICENSE`](./LICENSE) for the full text.


## Author information<a id="author-information"></a>

This [project](https://foundata.com/en/projects/) was created and is maintained by [foundata](https://foundata.com/).
