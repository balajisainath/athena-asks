# Azure deployment (Container Apps + Key Vault)

The app code is the same everywhere; only configuration changes. In Azure:

- `APP_ENV=prod` selects `config/settings.prod.yaml`: Key Vault first, no debug output, no client model choice,
  no silent fallback to the offline rules model.
- `NM__SECRETS__AZURE_KEYVAULT_URL` and `AZURE_CLIENT_ID` are injected by `main.bicep`. The app authenticates
  to Key Vault with the user-assigned managed identity (`DefaultAzureCredential`). There are no keys in app settings.
- Model chains per role are parameters (`mentorModels`, ...), so switching provider is a redeploy, not a code change.

| Resource | Name |
|---|---|
| Log Analytics | `nm-law-<env>` |
| Managed identity | `nm-id-<env>` (AcrPull on ACR, Key Vault Secrets User on the vault) |
| Container registry | `nmcr<env>` |
| Key Vault (RBAC) | `nm-kv-<env>` |
| Container Apps environment | `nm-cae-<env>` |
| Container App | `nm-app-<env>` (port 8000, `/healthz` liveness, `/readyz` readiness, sticky sessions) |

## First deployment

```bash
RG=rg-news-mentor-dev; ENV=dev
az group create -n $RG -l centralindia
# 1) Registry, vault, identity, environment (no app yet)
az deployment group create -g $RG -f infra/azure/main.bicep -p infra/azure/$ENV.bicepparam
# 2) Secrets (names match config/settings.yaml); you need "Key Vault Secrets Officer" on the vault to write them
az keyvault secret set --vault-name nm-kv-$ENV --name anthropic-api-key --value "<key>"
az keyvault secret set --vault-name nm-kv-$ENV --name openai-api-key --value "<key>"
# 3) Build in ACR (includes the azure extra for the Key Vault client)
az acr build -r nmcr$ENV -t news-mentor:latest --build-arg EXTRAS="anthropic azure" .
# 4) Deploy the app
az deployment group create -g $RG -f infra/azure/main.bicep -p infra/azure/$ENV.bicepparam -p deployApp=true
```

Rotating a key: `az keyvault secret set` a new version. The app's secret cache (`secrets.cache_ttl_seconds`)
picks it up without a restart.

## Status

`main.bicep` has not been run through `az bicep build` or deployed from this machine, because the Azure CLI was not
usable here. Validate it with `az bicep build -f infra/azure/main.bicep` and a `what-if` before the first deployment.
