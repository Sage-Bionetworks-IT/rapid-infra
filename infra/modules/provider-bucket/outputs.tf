output "project_id" {
  description = "The project's Synapse ID"
  value       = synapse_project.this.id
}

output "sts_folder_id" {
  description = "The Synapse ID of the folder that issues upload credentials, which tools/contribute.py takes"
  value       = synapse_folder.sts.id
}
