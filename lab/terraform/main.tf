terraform {
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.107"
    }
  }
}

provider "proxmox" {
  endpoint = "https://192.168.100.242:8006/"
  insecure = true
}

data "proxmox_virtual_environment_vms" "all" {}

output "vms" {
  value = [for v in data.proxmox_virtual_environment_vms.all.vms : "${v.vm_id} ${v.name} (${v.node_name})"]
}

