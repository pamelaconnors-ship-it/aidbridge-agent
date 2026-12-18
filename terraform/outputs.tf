output "cloud_run_service_uri" {
  description = "Deployed AidBridge Cloud Run service URI (requires authenticated invocation)."
  value       = google_cloud_run_v2_service.aidbridge_runtime.uri
}

output "runtime_service_account_email" {
  description = "Least-privilege service account email assigned to AidBridge."
  value       = google_service_account.aidbridge_runtime_sa.email
}

output "gemini_secret_resource_name" {
  description = "Secret Manager resource name where the Gemini API key version must be uploaded out-of-band."
  value       = google_secret_manager_secret.gemini_api_key.name
}

output "dlp_inspect_template_name" {
  description = "Cloud DLP inspect template resource name (empty if DLP disabled)."
  value       = var.enable_cloud_dlp ? google_data_loss_prevention_inspect_template.aidbridge_pii[0].name : ""
}

output "agent_engine_staging_bucket" {
  description = "Private GCS staging bucket URI for Vertex AI Agent Engine deployments."
  value       = "gs://${google_storage_bucket.agent_engine_staging.name}"
}
