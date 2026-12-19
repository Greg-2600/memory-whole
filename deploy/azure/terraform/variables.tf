variable "location" {
  description = "Azure region for the shared host VM."
  type        = string
  default     = "northcentralus"
}

variable "resource_group_name" {
  description = "Name of the existing resource group holding the shared host VM."
  type        = string
  default     = "memory-whole-rg"
}

variable "public_ip_name" {
  description = "Name of the existing public IP resource associated with the shared host."
  type        = string
  default     = "memory-whole-pip"
}

variable "hostname" {
  description = "Fully qualified domain name served by Caddy for memory-whole."
  type        = string
  default     = "memory-whole.westcountytech.com"
}

variable "compose_project_dir" {
  description = "Filesystem path on the host where the Docker Compose project is deployed."
  type        = string
  default     = "/opt/memory-whole"
}

variable "app_port" {
  description = "Container port exposed by memory-whole."
  type        = number
  default     = 4747
}

variable "tags" {
  description = "Tags associated with the shared host resources."
  type        = map(string)
  default     = {}
}
