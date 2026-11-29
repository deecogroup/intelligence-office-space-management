# tflint settings for every folder under infra/ (run with `tflint --recursive` from infra/).
# The azurerm ruleset checks values Terraform itself cannot (SKUs, names, deprecated arguments).

config {
  call_module_type = "local"
}

plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

plugin "azurerm" {
  enabled = true
  version = "0.33.0"
  source  = "github.com/terraform-linters/tflint-ruleset-azurerm"
}
