# Remote state in the Azure Storage account created by infra/bootstrap.
# The account, container and key are in backend.hcl:
#   terraform init -backend-config=backend.hcl
# Sign-in is Azure AD only; the state account has shared keys turned off.

terraform {
  backend "azurerm" {
    use_azuread_auth = true
  }
}
