# Run from the evaluation PC with WireGuard connected and exp reserved for this test.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$cfg = Join-Path $root 'Harness/run.remote.example.json'
if ($args.Count -gt 0) {
    if ($args.Count -ne 2 -or $args[0] -ne '--run-config' -or [string]::IsNullOrWhiteSpace($args[1])) {
        throw 'Usage: real_gpu_reduced_s1.ps1 [--run-config <path to run config JSON>]'
    }
    $cfg = (Resolve-Path -LiteralPath $args[1]).Path
}
Push-Location $root
try {
    $cli = 'Harness/harness.py'
    $settings = 'Harness/round.s1.reduced.json'
    $out = "Harness/outputs/real-reduced-s1-$([guid]::NewGuid().ToString('N'))"
    Write-Host "Output: $out"

    $cluster = Get-Content -Raw -LiteralPath $cfg | ConvertFrom-Json
    if ($cluster.backend -ne 'real_gpu' -or $cluster.context -ne 'capstone' -or $cluster.experiment_namespace -ne 'exp') {
        throw 'Expected the real_gpu configuration for capstone/exp.'
    }
    $report = & python $cli preflight --run-config $cfg
    $report | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Cluster preflight failed.' }
    $podList = ($report | ConvertFrom-Json).checks | Where-Object check -eq 'experiment_pod_list'
    if ($podList.detail -ne '0') { throw 'Expected an empty exp namespace before the integration test.' }

    $smoke = Join-Path $out 'single'
    & python $cli template-deploy --run-config $cfg --template Profiler/model-0.5b.yaml --http-port 8080 --out $smoke
    if ($LASTEXITCODE -ne 0) { throw "Single Pod deployment or completion failed. Inspect $smoke/meta." }
    $m = Get-Content -Raw "$smoke/meta/template-*.json" | ConvertFrom-Json
    if ($m.ready -ne $true -or !$m.node -or $m.http_request.status -ne 'ok' -or $m.cleanup -ne 'verified_absent') {
        throw "Single Pod readiness, completion or cleanup check failed. Inspect $smoke/meta."
    }
    Write-Host "PASS single Pod: node=$($m.node) HTTP=$($m.http_request.http_status) elapsed_ms=$($m.http_request.elapsed_ms)"

    foreach ($config in 'p1','p2') {
        $dir = Join-Path $out $config
        & python $cli run-series --run-config $cfg --settings $settings --series-id "reduced-$config" --configs $config --seeds 1 --out $dir
        if ($LASTEXITCODE -ne 0) { throw "Deployment failed for $config. Inspect $dir/meta and $dir/raw." }
        $m = Get-Content -Raw "$dir/meta/s1-*.json" | ConvertFrom-Json
        if ($m.status -ne 'completed' -or $m.scheduler_name -ne "sched-$config" -or
            $m.pods_planned -ne 7 -or $m.measurements.pods_ready -ne 7 -or
            $m.oom_evidence.complete -ne $true -or $null -eq $m.measurements.cuda_oom -or
            $m.measurements.cuda_oom -ne 0 -or $m.cleanup -ne 'verified_absent') {
            throw "Reduced S1 acceptance check failed for $config. Inspect $dir/meta and $dir/raw."
        }
        Write-Host "PASS $config ($($m.run_id)): 7/7 Ready, CUDA OOM=0, cleanup verified"
        if ((Read-Host "Confirm with the extender operator that no active ledger entries remain after $config. Enter clear to continue") -ne 'clear') {
            throw "Ledger cleanup not confirmed after $config."
        }
    }
} finally {
    Pop-Location
}
