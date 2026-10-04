#Requires -Version 7.0
[CmdletBinding()]
param()

# Delegate instance validation to installed Test-Json; no custom Schema engine.
$ErrorActionPreference = 'Stop'
$schemaDirectory = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../schemas'))
$fixtureDirectory = Join-Path $PSScriptRoot 'schema-instances'
$failures = [Collections.Generic.List[string]]::new()
$caseCount = 0
$copyCaseCount = 0

function Copy-Record($Record) {
    ConvertTo-Json -InputObject $Record -Depth 100 -Compress | ConvertFrom-Json -AsHashtable
}

function Invoke-RecordCase([string]$Label, [string]$SchemaName, $Record, [bool]$Expected) {
    $json = ConvertTo-Json -InputObject $Record -Depth 100 -Compress
    Invoke-InstanceCase -Label $Label -Json $json -Expected $Expected -SchemaFile (Join-Path $schemaDirectory "$SchemaName.schema.json")
    $script:caseCount++
}

function Invoke-CopyCase([string]$Label, $Original, $Intent, $Plan, [bool]$Expected) {
    # Bounded Protocol oracle, independent of JSON Schema validation below.
    $actual = $Original.operation_id -ceq $Intent.operation_id -and
        $Intent.operation_id -ceq $Plan.operation_id -and
        $Original.original_plan_digest -ceq $Intent.original_plan_digest -and
        $Intent.original_plan_digest -ceq $Plan.original_plan_digest -and
        $Original.targets.Count -eq $Intent.targets.Count -and
        $Intent.targets.Count -eq $Plan.targets.Count
    foreach ($field in $Intent.Keys | Where-Object { $_ -cne 'schema_version' }) {
        $actual = $actual -and $Plan.ContainsKey($field) -and
            (ConvertTo-Json -InputObject $Intent[$field] -Depth 100 -Compress) -ceq
            (ConvertTo-Json -InputObject $Plan[$field] -Depth 100 -Compress)
    }
    for ($i = 0; $i -lt $Original.targets.Count; $i++) {
        $source = $Original.targets[$i]
        $copied = $Intent.targets[$i]
        foreach ($field in @('ordinal', 'logical_target')) {
            $actual = $actual -and $copied.ContainsKey($field) -and $copied[$field] -ceq $source[$field]
        }
        foreach ($image in @('before', 'after')) {
            foreach ($part in @('state', 'digest', 'blob_locator')) {
                $field = "original_${image}_${part}"
                $actual = $actual -and $copied.ContainsKey($field) -and $copied[$field] -ceq $source["${image}_${part}"]
            }
        }
        $actual = $actual -and (ConvertTo-Json -InputObject $copied -Depth 100 -Compress) -ceq
            (ConvertTo-Json -InputObject $Plan.targets[$i] -Depth 100 -Compress)
    }
    if ($actual -ne $Expected) { $failures.Add("${Label}: copy expected=$Expected actual=$actual") }
    $script:copyCaseCount++
}

function Invoke-InstanceCase {
    param([string]$Label, [string]$Json, [bool]$Expected, [string]$SchemaFile, [string]$Schema)
    $validationErrors = @()
    try {
        if ($SchemaFile) {
            $actual = Test-Json -Json $Json -SchemaFile $SchemaFile -ErrorAction SilentlyContinue -ErrorVariable validationErrors
        } else {
            $actual = Test-Json -Json $Json -Schema $Schema -ErrorAction SilentlyContinue -ErrorVariable validationErrors
        }
        # Resolution, schema compilation and malformed JSON errors are failures,
        # never evidence that an intentionally invalid instance was rejected.
        $unexpectedErrors = @($validationErrors | Where-Object {
            $_.FullyQualifiedErrorId -notlike 'InvalidJsonAgainstSchema*'
        })
        if ($unexpectedErrors.Count -gt 0) {
            $failures.Add("${Label}: validator error: $($unexpectedErrors[0].FullyQualifiedErrorId)")
        } elseif ($actual -isnot [bool] -or $actual -ne $Expected) {
            $failures.Add("${Label}: expected=$Expected actual=$actual")
        }
    } catch {
        $failures.Add("${Label}: validator exception: $($_.Exception.Message)")
    }
}

try {
    $command = Get-Command Test-Json -CommandType Cmdlet
    Write-Output "PowerShell=$($PSVersionTable.PSVersion); Test-Json=$($command.Version); dialect=draft-2020-12"
    # Behavioural dialect check: a draft-07 engine ignoring prefixItems must fail.
    $tupleSchema = '{"$schema":"https://json-schema.org/draft/2020-12/schema","type":"array","prefixItems":[{"const":"v2"}],"items":false,"minItems":1}'
    Invoke-InstanceCase -Label 'dialect/valid' -Json '["v2"]' -Expected $true -Schema $tupleSchema
    Invoke-InstanceCase -Label 'dialect/wrong-prefix' -Json '["v1"]' -Expected $false -Schema $tupleSchema
    Invoke-InstanceCase -Label 'dialect/extra-item' -Json '["v2",0]' -Expected $false -Schema $tupleSchema

    $schemas = @(Get-ChildItem -LiteralPath $schemaDirectory -Filter '*.schema.json' -File | Sort-Object Name)
    $concrete = @($schemas | Where-Object Name -ne 'common.schema.json')
    $bundles = @(Get-ChildItem -LiteralPath $fixtureDirectory -Filter '*.cases.json' -File | Sort-Object Name)
    $expectedNames = @($concrete.Name) + 'common.schema.json'
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($file in $bundles) {
        $bundle = Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json -AsHashtable
        if ($bundle.schema -notin $expectedNames -or -not $seen.Add($bundle.schema)) {
            throw "Unknown/duplicate fixture schema: $($bundle.schema)"
        }
        $shared = $bundle.schema -eq 'common.schema.json'
        if ($shared) {
            if ($bundle.kind -ne 'shared_defs') { throw 'common is shared defs, not a concrete record' }
            $schemaFile = Join-Path $fixtureDirectory 'common-defs.probe.schema.json'
            $defs = (Get-Content -LiteralPath (Join-Path $schemaDirectory 'common.schema.json') -Raw | ConvertFrom-Json -AsHashtable)['$defs']
            $probe = Get-Content -LiteralPath $schemaFile -Raw | ConvertFrom-Json -AsHashtable
            if (@(Compare-Object @($defs.Keys | Sort-Object) @($probe.required | Sort-Object)).Count -ne 0) {
                throw 'Shared defs probe coverage differs from common'
            }
            foreach ($name in $defs.Keys) {
                if ($probe.properties[$name]['$ref'] -cne "../../schemas/common.schema.json#/`$defs/$name") {
                    throw "Shared probe must reference the real common def: $name"
                }
                if (@($bundle.cases | Where-Object { -not $_.expected_valid -and $_.target -eq $name }).Count -eq 0) {
                    throw "Missing targeted shared negative: $name"
                }
            }
        } else {
            if ($bundle.kind -ne 'concrete_record') { throw "Wrong fixture kind: $($bundle.schema)" }
            $schemaFile = Join-Path $schemaDirectory $bundle.schema
        }
        $caseNames = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
        foreach ($case in $bundle.cases) {
            if ($case.expected_valid -isnot [bool] -or -not $case.rationale -or -not $caseNames.Add($case.name) -or -not $case.ContainsKey('instance')) {
                throw "Incomplete/duplicate case in $($file.Name)"
            }
            $json = ConvertTo-Json -InputObject $case.instance -Depth 100 -Compress
            Invoke-InstanceCase -Label "$($bundle.schema)/$($case.name)" -Json $json -Expected $case.expected_valid -SchemaFile $schemaFile
            $caseCount++
        }
        if (@($bundle.cases | Where-Object expected_valid -eq $true).Count -eq 0 -or
            @($bundle.cases | Where-Object expected_valid -eq $false).Count -eq 0) {
            throw "Both valid and invalid instances required: $($file.Name)"
        }
        Write-Output "$($bundle.schema): $($bundle.cases.Count) cases ($($bundle.kind))"
    }
    if ($seen.Count -ne $expectedNames.Count) { throw 'Concrete/shared schema fixture inventory is incomplete' }

    # Independent complete-checkpoint inventory, covering every omitted field.
    # Generate in memory from fixed positive seeds; never rewrite fixture files.
    $checkpointFields = @('status', 'stage', 'next_action', 'completed', 'constraints',
        'supersede_constraints', 'evidence_refs', 'open_questions',
        'resolve_open_questions', 'plan_refs', 'verification')
    foreach ($name in @('checkpoint-payload', 'finalize-request-wire')) {
        $bundle = Get-Content -LiteralPath (Join-Path $fixtureDirectory "$name.cases.json") -Raw | ConvertFrom-Json -AsHashtable
        $seed = @($bundle.cases | Where-Object expected_valid -eq $true)[0].instance
        Invoke-RecordCase "checkpoint/$name/positive-control" $name $seed $true
        $fields = $checkpointFields
        if ($name -eq 'checkpoint-payload') { $fields = @('schema_version') + $fields }
        foreach ($field in $fields) {
            $bad = Copy-Record $seed
            $checkpoint = if ($name -eq 'checkpoint-payload') { $bad } else { $bad.checkpoint }
            $checkpoint.Remove($field)
            Invoke-RecordCase "checkpoint/$name/omitted-$field" $name $bad $false
        }
        foreach ($status in @('ready', 'blocked_human', 'paused', 'done')) {
            $bad = Copy-Record $seed
            $checkpoint = if ($name -eq 'checkpoint-payload') { $bad } else { $bad.checkpoint }
            $checkpoint.status = $status
            Invoke-RecordCase "checkpoint/$name/unsupported-$status" $name $bad $false
        }
    }

    # Reuse the checked-in legal original no-op; never invent an after locator.
    $packageCases = Get-Content -LiteralPath (Join-Path $fixtureDirectory 'transaction-package.cases.json') -Raw | ConvertFrom-Json -AsHashtable
    $sourceCase = @($packageCases.cases | Where-Object name -eq 'valid-preserve-present-optional')
    if ($sourceCase.Count -ne 1 -or $sourceCase[0].expected_valid -ne $true) { throw 'Missing legal original preserve fixture' }
    $original = Copy-Record $sourceCase[0].instance
    $noop = $original.targets[1]
    if ($noop.disposition -cne 'preserve_current' -or $noop.before_state -cne 'present' -or
        $noop.after_state -cne 'present' -or $noop.before_digest -cne $noop.after_digest -or
        $null -ne $noop.after_blob_locator) { throw 'Original preserve fixture no longer exercises present/null' }
    $records = @{}
    foreach ($name in @('original-plan', 'resolution-intent', 'resolution-plan')) {
        $bundle = Get-Content -LiteralPath (Join-Path $fixtureDirectory "$name.cases.json") -Raw | ConvertFrom-Json -AsHashtable
        $records[$name] = Copy-Record ($bundle.cases | Where-Object name -eq 'valid').instance
    }
    $originalPlan = $records['original-plan']
    $originalPlan.plan_digest = $original.original_plan_digest
    $originalPlan.targets = @($original.targets | ForEach-Object { $t = Copy-Record $_; $t.Remove('path_safety'); $t })
    $intent = $records['resolution-intent']
    $plan = $records['resolution-plan']
    foreach ($record in @($intent, $plan)) {
        foreach ($source in $original.targets) {
            $target = $record.targets[$source.ordinal]
            foreach ($image in @('before', 'after')) {
                foreach ($part in @('state', 'digest', 'blob_locator')) {
                    $target["original_${image}_${part}"] = $source["${image}_${part}"]
                }
            }
        }
    }
    Invoke-RecordCase 'copy/original-package' 'transaction-package' $original $true
    Invoke-RecordCase 'copy/original-plan' 'original-plan' $originalPlan $true
    Invoke-RecordCase 'copy/preserve-present-intent' 'resolution-intent' $intent $true
    Invoke-RecordCase 'copy/preserve-present-plan' 'resolution-plan' $plan $true
    Invoke-CopyCase 'copy/original-intent-plan' $original $intent $plan $true

    # A resolution may write even when its original target was a no-op.
    $writeIntent = Copy-Record $intent
    $writeIntent.targets[1].disposition = 'apply_resolution_after'
    $writeIntent.targets[1].resolution_state = 'present'
    $writeIntent.targets[1].resolution_digest = 'b' * 64
    $writeIntent.targets[1].resolution_blob_locator = 'transactions/op-1/blobs/resolution-after-1'
    $writePlan = Copy-Record $plan
    $writePlan.targets = Copy-Record $writeIntent.targets
    Invoke-RecordCase 'copy/original-noop-resolution-write-intent' 'resolution-intent' $writeIntent $true
    Invoke-RecordCase 'copy/original-noop-resolution-write-plan' 'resolution-plan' $writePlan $true
    Invoke-CopyCase 'copy/original-noop-resolution-write' $original $writeIntent $writePlan $true

    # Both present-before/same-digest write and absent-before write need blobs.
    foreach ($ordinal in @(0, 3)) {
        foreach ($part in @('digest', 'blob_locator')) {
            foreach ($omit in @($false, $true)) {
                foreach ($name in @('transaction-package', 'original-plan', 'resolution-intent', 'resolution-plan')) {
                    $record = Copy-Record (@{ 'transaction-package' = $original; 'original-plan' = $originalPlan;
                        'resolution-intent' = $intent; 'resolution-plan' = $plan }[$name])
                    $field = if ($name -like 'resolution-*') { "resolution_$part" } else { "after_$part" }
                    if ($omit) { $record.targets[$ordinal].Remove($field) } else { $record.targets[$ordinal][$field] = $null }
                    Invoke-RecordCase "write/$name/$ordinal/$part/omit=$omit" $name $record $false
                }
            }
        }
        $badIntent = Copy-Record $intent
        $badIntent.targets[$ordinal].original_after_blob_locator = $null
        $badPlan = Copy-Record $plan
        $badPlan.targets = Copy-Record $badIntent.targets
        Invoke-CopyCase "copy/original-write-$ordinal-missing-locator" $original $badIntent $badPlan $false
    }
    # Present original images still require digests even when the locator is null.
    foreach ($name in @('resolution-intent', 'resolution-plan')) {
        $bad = Copy-Record $records[$name]
        $bad.targets[1].original_after_digest = $null
        Invoke-RecordCase "copy/$name/preserve-present-missing-digest" $name $bad $false
    }
    $badPlan = Copy-Record $plan
    $badPlan.targets[1].original_after_blob_locator = $badPlan.targets[1].original_before_blob_locator
    Invoke-CopyCase 'copy/plan-invents-noop-after-locator' $original $intent $badPlan $false
    Write-Output "Cross-record preserve/write coverage: $copyCaseCount copy assertions"
    # Native typing of the exact leaves and parents used by the final bottom-up oracle.
    $finalVectors = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'final_p1_golden_vectors.json') -Raw | ConvertFrom-Json -AsHashtable
    foreach ($pair in @(
        @('workspace-components', $finalVectors.workspace.components),
        @('workspace-fingerprint', $finalVectors.workspace.fingerprint),
        @('transaction-package', $finalVectors.workspace.package),
        @('storage-measurement', $finalVectors.storage.measurement),
        @('reservation-ledger', $finalVectors.storage.ledger),
        @('reservation', $finalVectors.storage.reservations['reservation-1'])
    )) {
        Invoke-RecordCase "final-bottom-up/$($pair[0])" $pair[0] $pair[1] $true
    }
    foreach ($prefix in @('clean', 'pending')) {
        $recovery = $finalVectors.recovery[$prefix]
        Invoke-RecordCase "final-cancel/$prefix/approval" 'initial-guard-cancellation' $recovery.approval $true
        Invoke-RecordCase "final-cancel/$prefix/publication" 'guard-publication' $recovery.publication $true
        Invoke-RecordCase "final-cancel/$prefix/lookup" 'lookup-authority' $recovery.lookup $true
    }
    if ($failures.Count -gt 0) { throw ($failures -join [Environment]::NewLine) }
    Write-Output "PASS: $($concrete.Count) concrete schemas; shared common defs; $caseCount instances; 3 dialect probes"
    exit 0
} catch {
    Write-Output "FAIL: $($_.Exception.Message)"
    exit 1
}
