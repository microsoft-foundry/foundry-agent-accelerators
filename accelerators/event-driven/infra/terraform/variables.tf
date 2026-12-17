# Every option is documented in docs/options.md. azd fills these from main.tfvars.json (${AZD_ENV_VALUE}).

variable "environment_name" {
  type        = string
  description = "azd environment name; used in every resource name."
  validation {
    condition     = length(var.environment_name) >= 1 && length(var.environment_name) <= 40
    error_message = "environment_name must be 1-40 characters."
  }
}

variable "location" {
  type        = string
  description = "Region for all resources. Must offer Foundry hosted agents and the chosen model (docs/deployment.md)."
}

variable "existing_resource_group" {
  type        = string
  default     = ""
  description = "Existing resource group in this subscription to deploy into without managing the group. Empty creates rg-<environment_name>."
}

variable "principal_id" {
  type        = string
  default     = ""
  description = "Object id of the deployer (azd sets AZURE_PRINCIPAL_ID)."
}

variable "principal_type" {
  type    = string
  default = "User"
  validation {
    condition     = contains(["User", "ServicePrincipal"], var.principal_type)
    error_message = "principal_type must be User or ServicePrincipal."
  }
}

variable "resource_tags" {
  type        = string
  default     = ""
  description = "Extra tags merged onto every resource as key=value pairs, e.g. Owner=me,CostCenter=123 (azd env RESOURCE_TAGS)."
}

variable "model_name" {
  type    = string
  default = "gpt-4.1-mini"
}

variable "model_version" {
  type    = string
  default = "2025-04-14"
}

variable "model_sku_name" {
  type    = string
  default = "GlobalStandard"
}

variable "model_capacity" {
  type    = number
  default = 50
}

variable "grounding_mode" {
  type        = string
  default     = "bundled"
  description = "bundled | foundry-iq | none (docs/options.md#grounding)."
  validation {
    condition     = contains(["bundled", "foundry-iq", "none"], var.grounding_mode)
    error_message = "grounding_mode must be bundled, foundry-iq or none."
  }
}

variable "search_sku" {
  type    = string
  default = "basic"
}

variable "search_location" {
  type        = string
  default     = ""
  description = "Region for Azure AI Search (foundry-iq only). Empty = same as location; set it when that region has no Search capacity."
}

variable "storage_sku" {
  type        = string
  default     = "Standard_LRS"
  description = "Redundancy SKU for Table Storage and Event Grid dead-letter storage."
  validation {
    condition     = contains(["Standard_LRS", "Standard_ZRS"], var.storage_sku)
    error_message = "storage_sku must be Standard_LRS or Standard_ZRS."
  }
}

variable "enable_private_networking" {
  type        = bool
  default     = false
  description = "VNet, private endpoints, VNet-injected hosted agents and an internal API (docs/private-networking.md)."
}

variable "allowed_ip_addresses" {
  type        = string
  default     = ""
  description = "Comma-separated public IPs/CIDRs allowed to reach the Foundry account when private networking is on."
}

variable "egress_mode" {
  type        = string
  default     = "Enforced"
  description = "Hosted-agent network egress policy mode (default deny either way): Enforced blocks unlisted hosts, Audit only logs them."
  validation {
    condition     = contains(["Enforced", "Audit"], var.egress_mode)
    error_message = "egress_mode must be Enforced or Audit."
  }
}

variable "agent_principal_id" {
  type        = string
  default     = ""
  description = "Hosted agent identity principal id (set automatically by the postdeploy hook)."
}

variable "api_image_name" {
  type        = string
  default     = ""
  description = "API image; azd sets SERVICE_API_IMAGE_NAME after the first deploy so re-provisioning keeps it."
}

variable "alert_email" {
  type    = string
  default = ""
}

variable "agent_name" {
  type    = string
  default = "claims-triage"
}

variable "routine_name" {
  type    = string
  default = "rt-triage"
}

variable "max_inflight_agent_runs" {
  type        = number
  default     = 4
  description = "Maximum number of active hosted-agent runs admitted by the API dispatcher."
  validation {
    condition     = var.max_inflight_agent_runs >= 1 && var.max_inflight_agent_runs == floor(var.max_inflight_agent_runs)
    error_message = "max_inflight_agent_runs must be a positive integer."
  }
}

variable "agent_run_timeout_seconds" {
  type        = number
  default     = 300
  description = "Seconds before the API run watchdog fences an unfinished agent run."
  validation {
    condition     = var.agent_run_timeout_seconds >= 1 && var.agent_run_timeout_seconds == floor(var.agent_run_timeout_seconds)
    error_message = "agent_run_timeout_seconds must be a positive integer."
  }
}

variable "agent_run_retry" {
  type        = string
  default     = "0"
  description = "Whether the run watchdog re-dispatches a failed agent run once before escalation."
  validation {
    condition     = contains(["0", "1"], var.agent_run_retry)
    error_message = "agent_run_retry must be 0 or 1."
  }
}
