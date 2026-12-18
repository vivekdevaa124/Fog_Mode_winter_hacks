param(
    [string]$AlertEmail = "nairv09072005@gmail.com",
    [string]$RailRadarApiKey = $env:RAILRADAR_API_KEY,
    [string]$Region = $env:AWS_DEFAULT_REGION
)

$ErrorActionPreference = "Stop"

# Refresh PATH in case AWS/SAM CLI was just installed in this session
$machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$env:Path = "$machinePath;$userPath"

if (-not (Get-Command aws -ErrorAction SilentlyContinue)) {
    throw "AWS CLI not found on PATH. Restart PowerShell and retry."
}
if (-not (Get-Command sam -ErrorAction SilentlyContinue)) {
    throw "SAM CLI not found on PATH. Restart PowerShell and retry."
}

if (-not $Region) {
    $Region = "ap-south-1"
}
$env:AWS_DEFAULT_REGION = $Region
$env:SAM_CLI_TELEMETRY = "0"

Write-Host "Checking AWS credentials..."
aws sts get-caller-identity | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "No active AWS credentials found. Paste your Builder Center Sandbox credentials first."
}

Write-Host "Building Fog Mode SAM package..."
sam build --template-file template.yaml
if ($LASTEXITCODE -ne 0) {
    throw "sam build failed."
}

$overrides = "AlertEmail=$AlertEmail"
if ($RailRadarApiKey) {
    $overrides = "$overrides RailRadarApiKey=$RailRadarApiKey"
}

Write-Host "Deploying stack 'fog-mode' to region $Region..."
sam deploy --stack-name fog-mode --region $Region --resolve-s3 --capabilities CAPABILITY_IAM --no-confirm-changeset --no-fail-on-empty-changeset --parameter-overrides $overrides
if ($LASTEXITCODE -ne 0) {
    throw "sam deploy failed."
}

Write-Host "`nDeployment complete! Stack outputs:"
aws cloudformation describe-stacks --stack-name fog-mode --region $Region --query "Stacks[0].Outputs" --output table
