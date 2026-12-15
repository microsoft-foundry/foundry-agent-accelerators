# Foundry Event-Driven Agent Accelerator - Terraform entry point (azd: infra.provider = terraform, infra.path = infra/terraform).
# Feature parity with infra/bicep: same resources, names, roles, options and azd output names.
# Switch with: python scripts/select_iac.py terraform
terraform {
  required_version = ">= 1.6"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.16"
    }
    azapi = {
      source  = "Azure/azapi"
      version = "~> 2.2"
    }
  }
  # Local state by default (azd keeps it under .azure/<env>/infra). For teams, add an azurerm remote-state
  # block plus infra/terraform/provider.conf.json (docs/deployment.md). Don't spell that block's keyword and
  # quote here: azd text-scans *.tf files and would then require provider.conf.json.
}

provider "azurerm" {
  features {
    resource_group {
      prevent_deletion_if_contains_resources = false
    }
    cognitive_account {
      purge_soft_delete_on_destroy = true
    }
  }
  storage_use_azuread = true
}

provider "azapi" {}

data "azurerm_client_config" "current" {}
data "azurerm_subscription" "current" {}
