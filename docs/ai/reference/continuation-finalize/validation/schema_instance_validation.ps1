#Requires -Version 7.0
[CmdletBinding()]
param()

# Delegate instance validation to installed Test-Json; no custom Schema engine.
$ErrorActionPreference = 'Stop'
$schemaDirectory = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../schemas'))
$fixtureDirectory = Join-Path $PSScriptRoot 'schema-instances'
$failures = [Collections.Generic.List[string]]::new()
$caseCount = 0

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
    if ($failures.Count -gt 0) { throw ($failures -join [Environment]::NewLine) }
    Write-Output "PASS: $($concrete.Count) concrete schemas; shared common defs; $caseCount instances; 3 dialect probes"
    exit 0
} catch {
    Write-Output "FAIL: $($_.Exception.Message)"
    exit 1
}
