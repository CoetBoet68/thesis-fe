# Response times and throughput

## Repeat the calculations

Use Git and Python 3.12 with pip and venv. Run these commands in a terminal on macOS or Linux. If you have already checked out `thesis-v1`, start at the third command in the repository root.

```sh
git clone -b thesis-v1 https://github.com/CoetBoet68/thesis-fe.git
cd thesis-fe
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r evaluation/requirements-test.txt
python -B evaluation/reproduce.py
```

[The dependency list](requirements-test.txt) applies to these checks only. The timing analysis uses only the Python standard library. After installation the check runs locally on the saved observations. No other repository, provider account, model download or running service is required. The script verifies [the checksums](SHA256SUMS) before scoring. A successful run ends with `All checks passed.` This means the calculations agree with the recorded results. Individual methods may still miss a performance target.

## Check the results

Table 27 uses [the 13 recorded requests](timing/site.jsonl). The mean was 3.623 s and the median was 3.625 s. The script counts individual API calls separately, including multiple calls in one request. It also checks the [repeat measurement](timing/recovery_site.jsonl) and the concurrent runs for Figure 35.

[The 100 conversations](conversations/paired.jsonl) included two turns each. The mean per turn was 3.955 s. Of 200 turns, 17 exceeded six seconds. The paired follow-ups also appear in the history study and count only once. Fresh timing measurements need the deployed services. The local script does not start the web application.
