variable "github_org" { type = string }
variable "selected_repository_ids" {
  type    = map(list(number))
  default = { winfotest = [], psai = [], oci = [] }
}
