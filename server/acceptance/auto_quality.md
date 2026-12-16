# InterviewBuddy Auto offline quality

Run both suites from this repository root with the InterviewBuddy server environment.

```powershell
$python = 'python'  # Run in the activated InterviewBuddy server environment.
$out = Join-Path ([System.IO.Path]::GetTempPath()) 'interviewbuddy-auto-quality'
New-Item -ItemType Directory -Force -Path $out | Out-Null
foreach ($suite in 'primary', 'confirmation') {
    & $python server/acceptance/auto_quality.py --suite $suite --baseline 70660b2 --output (Join-Path $out "$suite-baseline.json")
    if ($LASTEXITCODE -ne 0) { throw "Baseline failed for $suite" }
    & $python server/acceptance/auto_quality.py --suite $suite --frozen-candidate --output (Join-Path $out "$suite-candidate.json")
    if ($LASTEXITCODE -ne 0) { throw "Candidate failed for $suite" }
}
```

The baseline archives the exact dev commit. The candidate snapshots the current `server/app` working tree. The required backend CI job runs both candidate suites with `--frozen-candidate --compare-parent` using a two-commit checkout. This compares with the first parent of the tested commit, including the base of a pull request's preview merge. A policy edit must change the version and update both pins in `auto_quality.py` together. Every recorded initial route must carry `study-auto-v2.3`. This version identifies the existing policy under the new gate. Its decisions are unchanged.

The gate requires all 44 and 24 initial routes, respectively, with at least 25 and 18 correct, macro F1 at least 0.5625 and 0.7333, and no errors or invalid classifications. These are regression floors. The B10 intent benchmark measures a separate routing decision. Each JSON records suite identity, source and scorer digests, aggregate metrics, strata, and per-case outcomes.

| Suite | Adjacent fixture | SHA-256 |
| --- | --- | --- |
| Primary | `auto_quality_v1.json` | `e55a67f83a1b620bff605762b63a3ab5fc7ddfbc43ce26fcac99c6e95f92340d` |
| Confirmation | `auto_quality_confirmation_v1.json` | `f3bc87e8135a3711d153beb8d62f55095e1c1e580f42cdcf7a5d9e0c6ac056c9` |

Keep the adjacent `.gitattributes` with both fixtures. Its `-text` rules disable Git line-ending conversion for these paths, including checkouts with `core.autocrlf=true`. Use `Get-FileHash` for the file SHA-256. Use `git check-attr text -- server/acceptance/auto_quality_v1.json server/acceptance/auto_quality_confirmation_v1.json` to verify that both text attributes are unset.

Both suites run offline with synthetic rows and repositories. The archived baseline uses its original services. The candidate uses the domain modules and assembly hooks. Source, runner and session binding digests identify the code used for each run. The runner captures Auto's initial tier at the generation boundary. It blocks connections and never scores an LLM answer, a live provider choice, a database write or an Edge RPC. The primary suite evaluates initial tier and retrieval. The confirmation suite evaluates initial tier on new questions and returns zero retrieval cases. Keep judgement labels and case results out of future policy tuning.
