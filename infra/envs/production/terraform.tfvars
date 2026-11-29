# Production values. No secrets here: secrets live in Key Vault.
# The production subscription is not named yet (spec #18, open item 2). Until it is, plan
# and apply for production stop at the subscription_id validation in variables.tf.
subscription_id = "00000000-0000-0000-0000-000000000000"
environment     = "prd"
location        = "southeastasia"
owner           = "di.truong"
