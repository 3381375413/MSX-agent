# MSX-Agent research prototype

MSX-Agent turns an instruction into a bounded, reviewable EPANET-MSX run. The operator sees the exact proposed edit and authorizes its digest in a separate command. The run produces a report, concentration time series, and a receipt tying the results to the approved inputs and solver files.

This `v0.1.1-alpha` demonstrates the instruction-to-execution workflow on a fictional two-pipe network. The two species, `A` and `B`, illustrate a first-order conversion in water. The [demo generator](msx_agent/demo_case.py) defines the synthetic case in Python. The solver input files are created locally in the run directory.

## Run the example

Use Windows x64 and Python 3.12 with the Windows Python launcher. The prototype uses the Python standard library. Open PowerShell in the repository root.

1. Download `EPANET-MSX_2-0.zip` from the [USEPA EPANET-MSX 2.0 release](https://github.com/USEPA/EPANETMSX/releases/tag/EPANET-MSX-2.0). Save the ZIP under `vendor` and extract it. The tested ZIP has SHA-256 `bf586e1eac78fc387e5e5e9dbf94611a8e8025dd2038c773b083505d6f1d5608`.

   ```powershell
   New-Item -ItemType Directory -Force vendor, out | Out-Null
   # After saving the EPA zip as vendor/EPANET-MSX_2-0.zip
   Get-FileHash vendor/EPANET-MSX_2-0.zip -Algorithm SHA256
   Expand-Archive vendor/EPANET-MSX_2-0.zip vendor/epa
   $msxBackend = (Resolve-Path 'vendor/epa/EPANET-MSX_2-0').Path
   ```

   `$msxBackend` should contain `runepanetmsx.exe`, `epanet2.dll` and `epanetmsx.dll`. Keep the DLLs from the EPA distribution together. Use only a solver installation you trust. The prototype fingerprints its executable and colocated DLLs when it creates the proposal and again when it runs.

2. Create a proposal. The default planner runs locally with no API key and writes a preview for review.

   ```powershell
   py -3.12 -m msx_agent propose 'Set duration to 6 hours' `
     --backend-dir $msxBackend --proposal out/duration.json
   Get-Content out/duration.json
   ```

   Check that the proposal changes `[TIMES] DURATION` from `04:00` to `06:00`. The MSX reactions and report interval stay fixed. The proposal includes the original and runnable input hashes and the permitted output scope.

3. Review the proposal and enter the digest printed by `propose`.

   ```powershell
   $msxApproval = Read-Host 'Paste the reviewed proposal SHA-256'
   py -3.12 -m msx_agent run --backend-dir $msxBackend `
     --proposal out/duration.json --approve-sha256 $msxApproval --output runs
   ```

   The console prints the new run folder and the J2 summary. The run reports seven times from 0 to 21,600 seconds. `curves.csv` contains 14 rows across species `A` and `B`. At J2, `A` changes from about 1 to 0.9124 mg/L and `B` from 0 to 0.0876 mg/L. Open `report.rpt` for the solver's text report and `receipt.json` for the execution evidence.

   The proposal path is created exclusively. Choose a new filename to create another proposal.

## Inspect the implementation

| Step | Code | Evidence |
| --- | --- | --- |
| Interpret the instruction | [`plan.py`](msx_agent/plan.py), optional [`deepseek.py`](msx_agent/deepseek.py) | Planner identity and closed `set_time` operation |
| Validate and preview the edit | [`plan.py`](msx_agent/plan.py), [`inp_patch.py`](msx_agent/inp_patch.py) | Original value, edit location, candidate bytes and hashes |
| Authorize and launch | [`cli.py`](msx_agent/cli.py), [`runtime.py`](msx_agent/runtime.py) | Separate operator command, approved digest, Toolkit timing readback and solver identity |
| Read the result | [`binary.py`](msx_agent/binary.py), [`runtime.py`](msx_agent/runtime.py) | Checked dimensions, report times and finite values, plus CSV and output hashes |

The local planner accepts one explicit duration or report-interval instruction in English or Chinese. Examples include `Set report interval to 30 minutes` and `把模拟时长改为 6 小时`. The duration range is 1–24 h. Report intervals run from 5 to 60 min in 5 min increments and must divide the duration. Ambiguous requests stop at proposal time. The operator reviews exactly one change to the bundled case.

### Optional model-backed proposals

To check the model boundary independently of the solver, add `--planner deepseek` to `propose` and choose a fresh proposal filename. Set `DEEPSEEK_API_KEY` in your environment. This sends the instruction and a short schema prompt to DeepSeek and may incur usage charges. Use public demo instructions here. The provider generates proposal fields only. Local code checks the fields and values, and the operator reviews the interpretation and authorizes execution separately. Live provider performance and accuracy remain unmeasured. [DeepSeek JSON Output](https://api-docs.deepseek.com/guides/json_mode/)

### Scope and limits

`execution_status`, `integrity_validation_status`, and `numerical_validation_status` report separate outcomes. The public example validates execution and output integrity. Independent numerical validation is `NOT_EVALUATED`. The current scope is one local operator, two time fields, a fixed synthetic case, and Windows execution. Experiments on document-to-model reconstruction, broader scenarios, and agent effectiveness are ongoing.

## License and attribution

The prototype uses the [MIT License](LICENSE). It adapts the research implementation's approval-bound execution, byte-preserving INP edit helpers, Toolkit readback, and MSX binary decoding for the standalone case. EPANET and EPANET-MSX are installed separately from [USEPA EPANET-MSX](https://github.com/USEPA/EPANETMSX), under their upstream terms.
