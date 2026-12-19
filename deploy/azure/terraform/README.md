# Memory Whole Azure Terraform Module

This directory contains Terraform Infrastructure as Code (IaC) describing the **existing shared Azure VM host** for memory-whole.

## Important Note: NOT APPLIED

**This module is descriptive only and must never be applied.** It uses Terraform **data sources** (read-only lookups) to reference existing Azure infrastructure. It contains zero managed infrastructure resources, ensuring that Terraform can never propose creating, resizing, or destroying the shared VM, its network, or its public IP.

## Architecture and Shared Deployment Facts

- **Shared Host VM:** Deployed on an Azure for Students subscription shared with oobir and netweather (Standard_B2ats_v2 in North Central US).
- **Docker Compose:** Runs as `/opt/memory-whole` with service `memory_whole`, port `4747`, volume `mw_output`, and joins the external `oobir_default` Docker network.
- **TLS Termination:** Handled by Caddy in the `oobir` repo (`deploy/azure-compose`), which proxies `https://memory-whole.westcountytech.com` to the container.
- **DNS:** Managed via GoDaddy A record (TTL 600) outside Terraform.
- **Secrets & Authentication:** No credentials, subscription IDs, tenant IDs, SSH keys, or tokens are hardcoded. Authentication relies on Azure CLI or environment variables (`ARM_SUBSCRIPTION_ID`), as documented below.

## Commands

Run these checks locally from `deploy/azure/terraform/`:

```bash
terraform fmt -check -recursive
terraform init -backend=false -input=false
terraform validate
tflint
```

## State and Import Workflow

If anyone in the future ever wishes to adopt these resources into Terraform management:
1. Never run `terraform apply` against the unmanaged shared host.
2. Convert data sources to managed resources and perform `terraform import` into a separate remote state storage account.
3. Obtain explicit project owner approval before any state changes. State files must never be committed to git.
