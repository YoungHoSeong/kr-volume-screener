#!/usr/bin/env bash
# results.enc 는 암호화 덩어리라 git 이 병합하지 못한다.
# 동시에 다른 워크플로가 푸시했으면: 원격 results.enc 를 풀고, 이번 실행이 만든 파일을 덮어쓴 뒤 다시 묶어 푸시한다.
set -euo pipefail
msg="$1"
git config user.name "screener-bot"
git config user.email "screener-bot@users.noreply.github.com"
git rm -r -q --cached results 2>/dev/null || true
grep -qx 'results/' .gitignore || echo 'results/' >> .gitignore
rm -rf /tmp/results_mine && cp -r results /tmp/results_mine
# 이번 실행이 시작할 때의 결과(base)와 비교해 '이번에 바뀐 파일'만 덮어쓴다.
# (전체를 덮으면 같은 시간에 돈 다른 워크플로가 만든 새 결과를 오래된 사본으로 되돌린다)
# vault.py unpack 은 아카이브 안의 'results/' 를 dst 의 부모 폴더에 푼다 → dst 를 .../results 로 줘야 한다
rm -rf /tmp/base_x && mkdir -p /tmp/base_x
if git show "${GITHUB_SHA:-HEAD}:results.enc" > /tmp/base.enc 2>/dev/null && [ -s /tmp/base.enc ]; then
  python vault.py unpack /tmp/base.enc /tmp/base_x/results >/dev/null 2>&1 || true
fi
rm -rf /tmp/results_base && mv /tmp/base_x/results /tmp/results_base 2>/dev/null || mkdir -p /tmp/results_base
if [ -z "$(ls -A /tmp/results_base)" ] && git cat-file -e "${GITHUB_SHA:-HEAD}:results.enc" 2>/dev/null; then
  echo "기준 결과를 풀지 못함 — 오래된 사본으로 덮어쓰지 않도록 저장 중단"; exit 1
fi
rm -rf /tmp/results_changed && mkdir -p /tmp/results_changed
( cd /tmp/results_mine && find . -type f ) | while read -r f; do
  if ! cmp -s "/tmp/results_mine/$f" "/tmp/results_base/$f"; then
    mkdir -p "/tmp/results_changed/$(dirname "$f")" && cp "/tmp/results_mine/$f" "/tmp/results_changed/$f"
  fi
done
echo "이번 실행에서 바뀐 결과 파일 $(find /tmp/results_changed -type f | wc -l)개"
for i in 1 2 3 4 5; do
  git fetch -q origin main
  git reset -q origin/main          # 인덱스만 원격에 맞춤 (다른 커밋을 되돌리지 않음)
  git checkout -q origin/main -- results.enc 2>/dev/null || true
  if [ -f results.enc ]; then rm -rf results && python vault.py unpack results.enc results; fi
  mkdir -p results && cp -r /tmp/results_changed/. results/
  python vault.py pack results results.enc
  git add .gitignore results.enc
  git diff --cached --quiet && { echo "변경 없음"; exit 0; }
  git commit -q -m "$msg"
  git push -q origin HEAD:main && { echo "저장 완료 (시도 $i)"; exit 0; }
  echo "푸시 충돌 — 재시도 $i"; sleep $((i * 5))
done
exit 1
