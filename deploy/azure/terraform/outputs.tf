output "resource_group_name" {
  description = "Name of the resource group holding the host resources."
  value       = data.azurerm_resource_group.host.name
}

output "location" {
  description = "Azure region of the resource group."
  value       = data.azurerm_resource_group.host.location
}

output "public_ip" {
  description = "Public IP address of the shared host."
  value       = data.azurerm_public_ip.host.ip_address
}

output "site_url" {
  description = "Public HTTPS URL for memory-whole."
  value       = "https://${var.hostname}"
}

output "compose_project_dir" {
  description = "Filesystem path of the Docker Compose project."
  value       = var.compose_project_dir
}

output "configured_location" {
  description = "Azure region configured for the shared host VM."
  value       = var.location
}

output "app_port" {
  description = "Container port exposed by memory-whole."
  value       = var.app_port
}

output "tags" {
  description = "Tags configured for the shared host resources."
  value       = var.tags
}
