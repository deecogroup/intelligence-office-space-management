# Container Registry for the app image (API and worker share one image).
# Admin user off: images are pulled by the app's managed identity (AcrPull, identity module)
# and pushed by the CI identity (AcrPush, #19). Basic and Standard cannot restrict network
# access (Premium only), so the registry is reachable from the internet with Azure AD sign-in
# only; anonymous pull stays off.

resource "azurerm_container_registry" "main" {
  # Registry names allow letters and digits only.
  name                   = "cr${replace(var.name_suffix, "-", "")}"
  location               = var.location
  resource_group_name    = var.resource_group_name
  sku                    = var.sku
  admin_enabled          = false
  anonymous_pull_enabled = false
  tags                   = var.tags
}
