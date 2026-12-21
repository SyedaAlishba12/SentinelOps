# Builds the SECOND banking-api image version (1.1.0) next to the known-good 1.0.0.
# It does not start or change any running container. Run it once, from the repo root:
#     powershell -ExecutionPolicy Bypass -File infrastructure/build_release_1_1_0.ps1
# Then check:  docker images sentinelops/banking-api     (you should see 1.0.0 and 1.1.0)
$ErrorActionPreference = "Stop"
$env:API_IMAGE_TAG = "1.1.0"
$env:API_RELEASE_PROFILE = "release-b"
try {
    docker compose --env-file .env -f infrastructure/docker-compose.yml build banking-api
} finally {
    Remove-Item Env:API_IMAGE_TAG -ErrorAction SilentlyContinue
    Remove-Item Env:API_RELEASE_PROFILE -ErrorAction SilentlyContinue
}
