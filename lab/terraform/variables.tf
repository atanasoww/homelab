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
