# Submission notes - Team UAV (co-38275)

Prepared at tick ~2720 of 10080 (12:55 local). Deliverables per `research/live_docs/SKILL.md` lines 92-98:
`github_repo_url` (public), `video_url` (public, 60 s max), `architecture_notes` (optional, 2,000 chars max).
Nothing was submitted, posted or pushed by this task. Two files were created: `README.md` and this file.

## 1. architecture_notes (paste the block below; 1,986 chars with the placeholder, limit 2,000)

Replace `$[FINAL]` with the final NEV before submitting. The tick-2703 numbers are from the local DB
(`snapshots.whoami` tick 2703, journal receipts); update them if you have time, otherwise they are accurate as dated.

```
Team UAV runs one Python daemon. INGEST: an HTTP cursor over the company stream into SQLite keyed (stream_epoch, seq), with epoch-reset, eviction-gap and backfill handling. WORLD: built only from free feeds (stream pulses plus nine free GETs), so planning costs no game fees. COORDINATION: three proposers feed one gate. (1) A deterministic mission playbook, a restart-safe state machine: build lifter and packed pod kit (compute cluster + solar power transmitter), buy propellant just before use, launch from Wenchang at azimuth 138.79 to leo_return on our own ascent and booster-return GNC programs, deploy, bind site-autonomy FDIR, verify revenue, replicate. Tug mode adds 13.5 t hydrolox tanker flights and free launch_transit probes; the server's refusal text gives the propellant needed for MEO. (2) An LLM swarm (revenue, ops, services, intel workers plus a commander) reads a compact digest and ranks proposals by expected NEV gain per dollar at risk; it may originate only six low-risk action kinds and can advise abort. (3) A sales desk for inbound contracts. VERIFIER (deterministic): action allowlist, known-id and placeholder checks, VM lint, spend caps ($50k per proposal unless a human signoff file raises it, $150k per tick, NEV floor), debris gate (6% collision risk), launch gates (test-stand pass, azimuth, weather). EXECUTOR: the only poster; journal-before-POST idempotency keys, receipt reconciliation, and a mission hold on any unconfirmed spend. Humans approve through signoff files; touch run/STOP is the kill switch. CAPITAL: replicate only while the last pod earns, cash is above a floor and observed wear is acceptable. RESULT, honestly: 7 of 7 launches reached orbit with booster recovery and 7 pods earned $1.1M by tick 2703, but we overrode our own research and the swarm commander and deployed in LEO; a debris surge halved pod health and our own buying drove LOX from $154 to $314/t. NEV at tick 2703: $2.84M against a $4.16M start. Final NEV: $[FINAL].
```

## 2. Demo video shot list (60 s total)

Record before 15:00 while the terminal is still available. Never show `.env`, the browser console token, or
`research/live_docs/SKILL.md` on screen. Use a large font; no narration is required if captions are added.

| Time | Shot | What to show | Caption |
|---|---|---|---|
| 0-6 s | Title | README architecture diagram (top of `README.md`) | "One daemon: ingest -> world -> playbook + LLM swarm -> verifier -> executor" |
| 6-16 s | Live loop | `grep -E "LAUNCH OK\|EARNING\|TRANSIT\|TANKING\|RESYNC\|HB tick" run/live.out \| tail -25` | "Deterministic playbook flying: 7 launches, 7 orbits, 7 boosters recovered" |
| 16-24 s | Swarm | `.venv/bin/python -m swarm.status --swarm` scrolled to "last swarm round" (commander assessment) | "4 specialist agents + commander rank by NEV gain per dollar at risk" |
| 24-34 s | Verifier | `tests/test_core.py` names, then `.venv/bin/python -m pytest -q tests` (25 passed, under 2 s) | "Nothing reaches the server without passing spend caps, debris gate, launch gates" |
| 34-42 s | Human gates | `ls signoffs/` and the signoff table in README; type (do not run) `touch run/STOP` | "Humans approve with files; one file stops everything" |
| 42-52 s | In-world | Game website: our 7 pods at `leo_return`, a flight playback (174 x 239 km, booster recovered), leaderboard row | "Tick 2482: first orbit. Ticks 2485-2589: seven revenue pods" |
| 52-60 s | Honest result | README "Honest assessment" section, NEV line | "Revenue $1.1M, but LEO debris cost us: NEV $2.84M at tick 2703 vs $4.16M start" |

Shot 2 command as typed (the table escapes the bars): `grep -E "LAUNCH OK|EARNING|TRANSIT|TANKING|RESYNC|HB tick" run/live.out | tail -25`
Notes: `swarm.status` is read-only on the DB but briefly probes `run/token.lock`; that is safe while the daemon runs.
`pytest` writes `.pytest_cache` and `__pycache__` only. If time is short, shots 2, 4 and 6 alone meet the brief
("swarm orchestration and in-world aerospace milestones").

## 3. Pre-publish checklist (repo is NOT yet a git repository: there is no `.git`, so there is no history to scrub)

### 3a. `.gitignore` status (current file has 4 lines: `.env`, `run/`, `.venv`, `__pycache__/`)

| Must be excluded | Currently excluded? |
|---|---|
| `.env` | yes |
| `run/` (logs, `swarm.db`, `swarm.db-wal`, `swarm.db-shm`, test-stand JSON, lock) | yes |
| `.venv` | yes |
| `signoffs/` | NO - add |
| `*.db`, `*.db-wal`, `*.db-shm` | NO as a pattern (only covered because all three sit in `run/`) - add |
| `.pytest_cache/` | NO - add |
| `spacerace-docs` (symlink to `../ground-segment/spacerace-docs`, outside the repo; would publish as a dangling link) | NO - add |
| `research/live_docs/` | NO - add (see 3b) |
| `research/v1_leaderboard*.json` | NO - add (see 3b) |
| `.claude/` | NO - add, or fix line 6 of `.claude/workflows/spacerace-research.js` (absolute home path) |

Lines to append to `.gitignore` (I did not edit it; this task was limited to two new files):
`signoffs/`, `*.db`, `*.db-wal`, `*.db-shm`, `.pytest_cache/`, `spacerace-docs`, `research/live_docs/`,
`research/v1_leaderboard*.json`, `.claude/`.

### 3b. Credential-shaped strings found (file and line only; values were never printed)

Scan: text and binary files under the repo, excluding `.env` and `.venv`, for `sr-`/`sk-` tokens of 10+ characters,
literal Bearer tokens, `sk-ant-`, `ghp_`, `AKIA`, `xox*-`, PEM private keys, JWTs, and quoted key/secret assignments.

| Location | Finding |
|---|---|
| `research/live_docs/SKILL.md` lines 29, 32, 34, 37 (twice), 40, 48, 102 | One distinct 38-character `sr-` string, hex-like, no placeholder words, used in the request examples. Treat it as a live credential. UNVERIFIED whether it equals our token (I did not read `.env`). |
| `research/v1_leaderboard.json:1`, `v1_leaderboard_snapB.json:1`, `v1_leaderboard_snapC.json:1`, `v1_leaderboard_t2190.json:1` | A second, different 38-character `sr-` string, at JSON path `leaderboard[].score.name` (a company name field on the public leaderboard). It looks like another team's leaked token; do not republish it. |
| `run/swarm.db` (binary, 1 match, `snapshots` row `leaderboard`) | Same leaderboard string. Already excluded by `run/`. |
| `swarm/api.py:21`, `tools/fetch_free.py:8` | Header built from the environment variable; no literal value. Safe. |
| Everything else | No hits for `sk-`, `sk-ant-`, `ghp_`, `AKIA`, `xox*-`, PEM or JWT patterns. |

To learn whether the SKILL.md string is our own token without displaying either (prints a count: 0 = different):
`grep -cFf <(grep -oE 'sr-[0-9a-f-]{20,}' research/live_docs/SKILL.md | sort -u) .env`
If it prints 1 or more, the docs were personalised with our token: exclude the file and do not share it anywhere.

### 3c. Other things to fix or decide before the repo is public

- [ ] `research/R1_proven_pipeline.md:3` contains an absolute home path with the local username. Edit or drop the file.
- [ ] `research/R1..R6_*.md` quote a sister team's internal files (`../ground-segment`, company co-37400). Get their
      agreement or publish only R2, R3, R5, R6 after a read-through.
- [ ] Keep `research/v1_catalog.json`: both test files load it (`tests/test_core.py:12`, `tests/test_mission.py:10`).
- [ ] `research/v1_comms.json`, `v1_p2p_*.json`, `v1_company_whoami.json` are raw server snapshots. No key names
      matching token/secret/key/password/email were found, but they add nothing for a reader; excluding them is simplest.
- [ ] `README.md` documents the signoff files, so ignoring `signoffs/` loses nothing; a fresh clone is dry-run by default.

### 3d. Publish sequence (run by a human; none of these were run by this task)

1. Append the 3a lines to `.gitignore`.
2. `git init`, then `git add -n .` and read the list. It must contain no `.env`, `run/`, `signoffs/`, `*.db`,
   `SKILL.md`, `v1_leaderboard*` or `.claude/` entries. Never use `git add -f`.
3. `git add . && git commit`, then re-check: `git ls-files | grep -E '\.env|^run/|^signoffs/|\.db|SKILL|leaderboard'`
   must print nothing, and `git grep -nE 'sr-[0-9a-f-]{20,}' | cut -d: -f1,2` must print nothing.
4. Create the GitHub repo as public (or private, push, re-check in the web UI, then switch to public).
   GitHub secret scanning is unlikely to recognise this token format, so step 3 is the real check.
5. Open the repo in a private browser window to confirm it is readable without login; do the same for the video link.
6. Submit `github_repo_url`, `video_url` and the section 1 text through the website console before organisers lock
   submissions (SKILL.md line 94). The 15:00 tool cutoff applies to this too if you submit from the terminal.

## 4. Facts used and what is unverified

- Verified from `run/swarm.db` (read-only) and `run/live.out`: 7 `LAUNCH OK` and 7 `POD n EARNING` lines (live.out lines
  23-226); NEV, cash and revenue at tick 2703 (`snapshots.whoami`); LOX $154/t to $314/t and lifter $113,534 to $151,334
  (journal receipts, ticks 2478-2683); LLM spend $0.67 over 10 calls (`llm` table); 25 tests pass (run offline today).
- Inferred, not proven: the server rollback near tick 2690-2697 (pod-8 assets gone, cash +$1.5M, repeated lifter
  prices); that the second swarm round was lost to a restart; that test stands account for the $4,750 pre-live NEV drop.
- Not verified: the debris tonnage history (only the latest catalog snapshot is stored); the final NEV; whether the
  repo and video URLs exist yet (neither was created here); the SKILL.md string's relation to our token.
