# Least-privilege IAM configuration for the AidBridge runtime service account.

resource "google_service_account" "aidbridge_runtime_sa" {
  project      = var.project_id
  account_id   = "aidbridge-runtime-${var.environment}"
  display_name = "AidBridge Runtime Service Account (${var.environment})"
  description  = "Least-privilege identity for AidBridge ADK runtime (Cloud Run / Agent Engine)."
}

# Scoped strictly to the single Gemini API key secret (NOT project-wide secretAccessor).
resource "google_secret_manager_secret_iam_member" "runtime_secret_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.gemini_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.aidbridge_runtime_sa.email}"
}

resource "google_project_iam_member" "runtime_vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.aidbridge_runtime_sa.email}"
}

resource "google_project_iam_member" "runtime_dlp_user" {
  count   = var.enable_cloud_dlp ? 1 : 0
  project = var.project_id
  role    = "roles/dlp.user"
  member  = "serviceAccount:${google_service_account.aidbridge_runtime_sa.email}"
}

resource "google_project_iam_member" "runtime_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.aidbridge_runtime_sa.email}"
}

resource "google_project_iam_member" "runtime_trace_agent" {
  project = var.project_id
  role    = "roles/cloudtrace.agent"
  member  = "serviceAccount:${google_service_account.aidbridge_runtime_sa.email}"
}

resource "google_storage_bucket_iam_member" "runtime_staging_object_admin" {
  bucket = google_storage_bucket.agent_engine_staging.name
  role   = "roles/storage.objectUser"
  member = "serviceAccount:${google_service_account.aidbridge_runtime_sa.email}"
}
