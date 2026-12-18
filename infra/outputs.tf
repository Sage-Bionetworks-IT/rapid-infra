output "projects" {
  description = "By bucket, its project's Synapse ID and its sts folder's, which tools/contribute.py takes"
  value       = { for name, b in module.provider_bucket : name => { project_id = b.project_id, sts_folder_id = b.sts_folder_id } }
}
