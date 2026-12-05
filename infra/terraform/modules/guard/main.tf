# Every resource of a disposable environment carries these tags (applied as provider default_tags).
# scripts/destroy_cloud.py refuses to touch anything that lacks tl:disposable=true.
variable "env_name" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.env_name))
    error_message = "env_name: 3-21 chars, lowercase letters, digits, hyphens."
  }
}

variable "owner" {
  type = string
  validation {
    condition     = length(trimspace(var.owner)) > 0
    error_message = "owner is mandatory."
  }
}

variable "expiry" {
  type        = string
  description = "UTC date (YYYY-MM-DD) after which the environment must be destroyed."
  validation {
    condition     = can(regex("^20[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$", var.expiry))
    error_message = "expiry must be a YYYY-MM-DD date."
  }
}

output "tags" {
  value = {
    "tl:disposable" = "true"
    "tl:env"        = var.env_name
    "tl:owner"      = var.owner
    "tl:expiry"     = var.expiry
    Project         = "TerritoryLens"
    Environment     = "disposable"
  }
}
