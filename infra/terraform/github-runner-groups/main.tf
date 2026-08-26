provider "github" { owner = var.github_org }
locals { groups = toset(["winfotest", "psai", "oci"]) }
resource "github_actions_runner_group" "groups" {
  for_each                   = local.groups
  name                       = each.value
  visibility                 = "selected"
  selected_repository_ids    = lookup(var.selected_repository_ids, each.value, [])
  allows_public_repositories = false
}
