# AidBridge GCP Infrastructure as Code
# Provisions:
#   - Required Google Cloud APIs
#   - Secret Manager secret container (secret version supplied out-of-band; zero hardcoded keys)
#   - Cloud DLP (Sensitive Data Protection) inspect template for active PII redaction
#   - Cloud Logging dedicated audit bucket + structured log sink
#   - Private GCS staging bucket for Vertex AI Agent Engine deployments
#   - Hardened Cloud Run v2 runtime service (least-privilege SA, internal/authenticated access)

locals {
  service_name = "aidbridge-agent-${var.environment}"
  common_labels = {
    app            = "aidbridge"
    environment    = var.environment
    managed_by     = "terraform"
    synthetic_only = "true"
  }
  required_apis = toset([
    "aiplatform.googleapis.com",
    "cloudtrace.googleapis.com",
    "dlp.googleapis.com",
    "logging.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
  ])
}

resource "google_project_service" "enabled_apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# 1. Secret Manager Container (NEVER store secret values in Terraform code or state)
resource "google_secret_manager_secret" "gemini_api_key" {
  project   = var.project_id
  secret_id = "aidbridge-gemini-api-key"
  labels    = local.common_labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.enabled_apis]
}

# 2. Cloud DLP (Sensitive Data Protection) Inspect Template for Active PII Redaction
resource "google_data_loss_prevention_inspect_template" "aidbridge_pii" {
  count        = var.enable_cloud_dlp ? 1 : 0
  parent       = "projects/${var.project_id}/locations/global"
  display_name = "AidBridge PII Redaction Template (${var.environment})"
  description  = "Detects resident PII prior to logging, tracing, or memory consolidation."

  inspect_config {
    min_likelihood = "POSSIBLE"

    info_types {
      name = "EMAIL_ADDRESS"
    }
    info_types {
      name = "PHONE_NUMBER"
    }
    info_types {
      name = "STREET_ADDRESS"
    }
    info_types {
      name = "US_SOCIAL_SECURITY_NUMBER"
    }
    info_types {
      name = "PERSON_NAME"
    }
    info_types {
      name = "DATE_OF_BIRTH"
    }
    info_types {
      name = "MEDICAL_RECORD_NUMBER"
    }
  }

  depends_on = [google_project_service.enabled_apis]
}

# 3. Dedicated Cloud Logging Bucket & Sink for Structured JSON Intent vs. Outcome Logs
resource "google_logging_project_bucket_config" "aidbridge_audit_logs" {
  project        = var.project_id
  location       = "global"
  bucket_id      = "aidbridge-audit-logs-${var.environment}"
  retention_days = var.log_retention_days
  description    = "PII-redacted structured JSON intent/outcome logs for AidBridge."

  depends_on = [google_project_service.enabled_apis]
}

resource "google_logging_project_sink" "aidbridge_audit_sink" {
  project     = var.project_id
  name        = "aidbridge-audit-sink-${var.environment}"
  destination = "logging.googleapis.com/${google_logging_project_bucket_config.aidbridge_audit_logs.name}"
  filter      = "resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"${local.service_name}\""

  unique_writer_identity = true
}

# 4. Private Staging Bucket for Vertex AI Agent Engine / ADK Deployments
resource "google_storage_bucket" "agent_engine_staging" {
  project                     = var.project_id
  name                        = "${var.project_id}-aidbridge-staging-${var.environment}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  labels                      = local.common_labels

  versioning {
    enabled = true
  }
}

# 5. Hardened Cloud Run v2 Service (Zero public unauthenticated allUsers IAM binding)
resource "google_cloud_run_v2_service" "aidbridge_runtime" {
  project  = var.project_id
  name     = local.service_name
  location = var.region
  ingress  = "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER"
  labels   = local.common_labels

  template {
    service_account = google_service_account.aidbridge_runtime_sa.email

    scaling {
      min_instance_count = 0
      max_instance_count = 5
    }

    containers {
      image = var.container_image

      env {
        name  = "AIDBRIDGE_ENVIRONMENT"
        value = var.environment
      }
      env {
        name  = "AIDBRIDGE_USE_SECRET_MANAGER"
        value = "true"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = var.region
      }
      env {
        name  = "AIDBRIDGE_FAST_MODEL"
        value = var.fast_model
      }
      env {
        name  = "AIDBRIDGE_REASONING_MODEL"
        value = var.reasoning_model
      }
      env {
        name  = "AIDBRIDGE_ENABLE_CLOUD_DLP"
        value = tostring(var.enable_cloud_dlp)
      }
      env {
        name  = "AIDBRIDGE_DLP_INSPECT_TEMPLATE"
        value = var.enable_cloud_dlp ? google_data_loss_prevention_inspect_template.aidbridge_pii[0].name : ""
      }
      env {
        name  = "AIDBRIDGE_LOG_LEVEL"
        value = "INFO"
      }
      env {
        name = "GOOGLE_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.gemini_api_key.secret_id
            version = "latest"
          }
        }
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }
    }
  }

  depends_on = [
    google_project_service.enabled_apis,
    google_secret_manager_secret_iam_member.runtime_secret_accessor,
  ]
}
