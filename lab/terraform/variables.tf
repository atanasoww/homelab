variable "admin_password" {
  type      = string
  sensitive = true
}

variable "node_name" {
  type    = string
  default = "pve2"
}

variable "template_id" {
  type    = number
  default = 9100
}

variable "ssh_public_key_file" {
  type    = string
  default = "~/.ssh/id_ed25519.pub"
}
