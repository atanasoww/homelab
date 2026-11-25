locals {
  k3s_nodes = {
    k3s-cp01 = { vmid = 320, ip = "192.168.100.235" }
    k3s-w01  = { vmid = 321, ip = "192.168.100.236" }
    k3s-w02  = { vmid = 322, ip = "192.168.100.237" }
  }
}

resource "proxmox_virtual_environment_vm" "k3s" {
  for_each = local.k3s_nodes

  name            = each.key
  vm_id           = each.value.vmid
  node_name       = var.node_name
  tags            = ["lab", "terraform", "k3s"]
  stop_on_destroy = true

  clone {
    vm_id = 9000
    full  = false # linked clone: секунди, почти без място
  }

  scsi_hardware = "virtio-scsi-single"
  operating_system { type = "l26" }
  agent            { enabled = true }

  cpu {
    cores = 2
    type  = "x86-64-v2-AES"
  }

  memory { dedicated = 2048 }

  network_device {
    bridge = "vmbr0"
    model  = "virtio"
  }

  serial_device {}
  vga { type = "serial0" }

  initialization {
    datastore_id = "local-lvm"
    interface    = "ide2"

    ip_config {
      ipv4 {
        address = "${each.value.ip}/24"
        gateway = "192.168.100.1"
      }
    }
    dns { servers = ["192.168.100.230", "1.1.1.1"] }

    user_account {
      username = "nasko"
      keys     = [trimspace(file(pathexpand(var.ssh_public_key_file)))]
    }
  }
}

output "k3s" {
  value = { for k, v in local.k3s_nodes : k => v.ip }
}
