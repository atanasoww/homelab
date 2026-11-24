locals {
  windows_vms = {
    dc01  = { vmid = 300, ip = "192.168.100.230", memory = 4096, dns = ["1.1.1.1"] }
    srv01 = { vmid = 301, ip = "192.168.100.231", memory = 2048, dns = ["192.168.100.230"] }
  }
}

resource "proxmox_virtual_environment_vm" "windows" {
  for_each = local.windows_vms

  name            = each.key
  vm_id           = each.value.vmid
  node_name       = var.node_name
  tags            = ["lab", "terraform", "windows"]
  stop_on_destroy = true

  clone {
    vm_id = var.template_id
    full  = true
  }

  bios          = "ovmf"
  machine       = "pc-q35-11.1"
  scsi_hardware = "virtio-scsi-single"

  operating_system { type = "win11" }
  agent            { enabled = false }

  cpu {
    cores = 2
    type  = "x86-64-v2-AES"
  }

  memory { dedicated = each.value.memory }

  network_device {
    bridge   = "vmbr0"
    model    = "virtio"
    firewall = true
  }

  initialization {
    datastore_id = "local-lvm"
    interface    = "ide2"
    type         = "configdrive2"

    ip_config {
      ipv4 {
        address = "${each.value.ip}/24"
        gateway = "192.168.100.1"
      }
    }
    dns { servers = each.value.dns }

    user_account {
      username = "Administrator"
      password = var.admin_password
    }
  }
}

output "windows" {
  value = { for name, vm in proxmox_virtual_environment_vm.windows : name => "${local.windows_vms[name].ip} (VM ${vm.vm_id})" }
}
