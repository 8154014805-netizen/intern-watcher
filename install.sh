#!/bin/bash
# ログイン時と30分おき（スリープ解除後を含む）に intern_watch.py auto を実行する
# LaunchAgent を登録する。解除は ./uninstall.sh
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.intern-watcher"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

PY="$(command -v python3)"
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Python 3.11 以上が必要です（今の python3: $("$PY" --version)）" >&2
  exit 1
fi

case "$DIR" in
  "$HOME/Desktop"*|"$HOME/Documents"*|"$HOME/Downloads"*)
    echo "注意: デスクトップ/書類/ダウンロード内に置くと、macOS の保護機能で自動実行が" >&2
    echo "      ファイルにアクセスできないことがあります。~/intern-watcher などがおすすめです。" >&2
    ;;
esac

mkdir -p "$DIR/data" "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>$DIR/intern_watch.py</string>
    <string>auto</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>1800</integer>
  <key>StandardOutPath</key><string>$DIR/data/launchd.log</string>
  <key>StandardErrorPath</key><string>$DIR/data/launchd.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "登録しました: $PLIST"
echo "ログイン時とスリープ解除後に新着をチェックし、新着があればダッシュボードを開きます。"
