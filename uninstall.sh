#!/bin/bash
# install.sh で登録した自動実行を解除する（収集したデータは消しません）
set -euo pipefail
LABEL="com.intern-watcher"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "自動実行を解除しました"
