# NOT APPLIED; describes the existing shared host deployment; CI only runs fmt, init -backend=false, and validate.
# This module uses data sources (read-only lookups) to model the existing Azure infrastructure
# for memory-whole. No resources are created, modified, resized, or destroyed by this code.
#
# Compose deployment facts:
# - Compose project directory: /opt/memory-whole
# - Container port: 4747
# - External Docker network: oobir_default
# - TLS termination and proxying: Caddy (managed in oobir repo, deploy/azure-compose)
# - DNS: GoDaddy A record (TTL 600) outside Terraform

provider "azurerm" {
  features {}
}

data "azurerm_resource_group" "host" {
  name = var.resource_group_name
}

data "azurerm_public_ip" "host" {
  name                = var.public_ip_name
  resource_group_name = data.azurerm_resource_group.host.name
}
