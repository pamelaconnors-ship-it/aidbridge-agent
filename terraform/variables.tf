variable "project_id" {
  description = "Target GCP project ID for AidBridge deployment (synthetic placeholder in tfvars.example)."
  type        = string
}

variable "region" {
  description = "Primary GCP deployment region."
  type        = string
  default     = "us-central1"
}

variable "environment" {
  description = "Deployment environment label (development, staging, production)."
  type        = string
  default     = "staging"

  validation {
    condition     = contains(["development", "staging", "production"], var.environment)
    error_message = "environment must be one of development, staging, or production."
  }
}

variable "container_image" {
  description = "Artifact Registry container image URI for the AidBridge ADK runtime."
  type        = string
  default     = "us-central1-docker.pkg.dev/example-project-id/aidbridge/aidbridge-agent:latest"
}

variable "fast_model" {
  description = "Fast Flash-tier Gemini model ID."
  type        = string
  default     = "gemini-3.5-flash-lite"
}

variable "reasoning_model" {
  description = "High-reasoning Gemini model ID for Care Plan synthesis."
  type        = string
  default     = "gemini-4-carbon"
}

variable "log_retention_days" {
  description = "Retention period (days) for AidBridge structured JSON audit logs."
  type        = number
  default     = 30
}

variable "enable_cloud_dlp" {
  description = "Enable Google Cloud DLP (Sensitive Data Protection) inspection template."
  type        = bool
  default     = true
}
