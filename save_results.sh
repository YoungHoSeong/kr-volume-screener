#!/usr/bin/env bash
# results.enc 는 암호화 덩어리라 git 이 병합하지 못한다.
# 동시에 다른 워크플로가 푸시했으면: 원격 results.enc 를 풀고, 이번 실행이 만든 파일을 덮어쓴 뒤 다시 묶어 푸시한다.
set -euo pipefail
msg="$1"
git config user.name "screener-bot"
git config user.email "screener-bot@users.noreply.github.com"
git rm -r -q --cached results 2>/dev/null || true
grep -qx 'results/' .gitignore || echo 'results/' >> .gitignore
cp -r results /tmp/results_mine
for i in 1 2 3 4 5; do
  git fetch -q origin main
  git reset -q origin/main          # 인덱스만 원격에 맞춤 (다른 커밋을 되돌리지 않음)
  git checkout -q origin/main -- results.enc 2>/dev/null || true
  if [ -f results.enc ]; then rm -rf results && python vault.py unpack results.enc results; fi
  mkdir -p results && cp -r /tmp/results_mine/. results/
  python vault.py pack results results.enc
  git add .gitignore results.enc
  git diff --cached --quiet && { echo "변경 없음"; exit 0; }
  git commit -q -m "$msg"
  git push -q origin HEAD:main && { echo "저장 완료 (시도 $i)"; exit 0; }
  echo "푸시 충돌 — 재시도 $i"; sleep $((i * 5))
done
exit 1
