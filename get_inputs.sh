#!/bin/sh
# Download the input files the scripts read, at the exact versions used for the results.
#   FlakeBench (FlakyLens repo, commit ec87cc2): FlakeBench_dataset.csv, filtered_tests_with_owner_sha.csv
#   IDoFT (commit 4903dc9): pr-data.csv, saved as idoft-pr-data.csv
set -e
cd "$(dirname "$0")"
FL=https://raw.githubusercontent.com/UT-SE-Research/FlakyLens/ec87cc2/FlakeBench
ID=https://raw.githubusercontent.com/TestingResearchIllinois/idoft/4903dc9233eead4e4191c66f9ed0b14eea091052
curl -sSfL -o FlakeBench_dataset.csv            "$FL/FlakeBench_dataset.csv"
curl -sSfL -o filtered_tests_with_owner_sha.csv "$FL/filtered_tests_with_owner_sha.csv"
curl -sSfL -o idoft-pr-data.csv                 "$ID/pr-data.csv"
ls -l FlakeBench_dataset.csv filtered_tests_with_owner_sha.csv idoft-pr-data.csv
