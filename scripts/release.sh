#!/bin/zsh
# PeaseBar 正式发布链：py2app 出包 → Developer ID 硬化运行时签名 → DMG → 苹果公证 → staple → 验证。
# 复用 PeaseTerm macOS 已打通的证书与公证资产（同 Team 37KWV797G8）。
#
# 用法：
#   ./scripts/release.sh            # 全流程（构建+签名+DMG+公证）
#   SKIP_BUILD=1 ./scripts/release.sh   # 跳过 py2app，直接签现有 dist/
#   SKIP_NOTARIZE=1 ...             # 只出签名 DMG，不公证（快速本地验证）
set -e
cd "$(dirname "$0")/.."

PY=/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14
# TSA 时间戳服务器：默认 Apple；Apple TSA 不可达时用第三方 RFC 3161 TSA 覆盖
# （公证接受可信第三方时间戳；2026-12-06 airport 全节点对 timestamp.apple.com 失败，
#  Sectigo 可用：TSA_URL=http://timestamp.sectigo.com ./scripts/release.sh）
TSA_URL="${TSA_URL:-}"
TS_ARGS=()
[ -n "$TSA_URL" ] && TS_ARGS=(--timestamp="$TSA_URL") || TS_ARGS=(--timestamp)

SIGN_ID="${SIGN_ID:-Developer ID Application: Lianbing Song (37KWV797G8)}"
CERTS="${CERTS:-../PeaseTerm/MacOS/certificates}"
KEY_ID=JM97TCV7PB
ISSUER=ae1cabe6-6659-490f-a143-fad83a145fbf
APP=dist/PeaseBar.app
DMG="dist/PeaseBar-$(defaults read "$(pwd)/${APP}/Contents/Info.plist" CFBundleShortVersionString 2>/dev/null || echo 1.0.0).dmg"   # 构建后再读才准（版本唯一源 peasebar/__init__.py）

# ---------- 1) 构建 ----------
if [[ "$SKIP_BUILD" != "1" ]]; then
  "$PY" setup.py py2app
  # 悬空软链会让验签必炸（T86②）；find 删除，无匹配不报错
  find "${APP}"/Contents/Resources/lib -maxdepth 2 -name config -type l -delete 2>/dev/null || true
fi

# ---------- 2) 签名：由内向外，全部 Developer ID + 时间戳；主程序带硬化运行时+entitlements ----------
# Apple TSA 偶发不可用，逐文件重试 3 次；已带时间戳的跳过（幂等可重跑）
sign_one() {
  local f="$1"
  codesign -dvv "$f" 2>&1 | grep -q '^Timestamp=' && return 0
  for i in 1 2 3; do
    codesign --force --options runtime "${TS_ARGS[@]}" --sign "$SIGN_ID" "$f" 2>/dev/null && return 0
    sleep 2
  done
  echo "签失败：$f" >&2; return 1
}
echo "== 签嵌套 Mach-O（dylib/so/framework）=="
find "${APP}/Contents/Frameworks" "${APP}/Contents/Resources" \
     \( -name '*.dylib' -o -name '*.so' \) -print0 2>/dev/null |
  while IFS= read -r -d '' f; do sign_one "$f"; done
find "${APP}/Contents/Frameworks" -maxdepth 1 -name '*.framework' -print0 2>/dev/null |
  while IFS= read -r -d '' f; do sign_one "$f"; done || true
for i in 1 2 3; do
  codesign --force --deep --options runtime "${TS_ARGS[@]}" \
    --entitlements entitlements.plist --sign "$SIGN_ID" "${APP}" 2>/dev/null && break
  sleep 3
done
codesign --verify --deep --strict "${APP}"
echo "== 签名 OK：$(codesign -dvv "${APP}" 2>&1 | awk -F= '/^Authority=Developer ID/{print $2}') =="

# ---------- 3) DMG ----------
rm -rf dist/dmgroot "${DMG}"
mkdir -p dist/dmgroot
cp -R "${APP}" dist/dmgroot/
ln -s /Applications dist/dmgroot/Applications
hdiutil create -volname PeaseBar -srcfolder dist/dmgroot -ov -format UDZO "${DMG}" >/dev/null
codesign --force "${TS_ARGS[@]}" --sign "$SIGN_ID" "${DMG}"
echo "== DMG：${DMG} ($(du -h "${DMG}" | awk '{print $1}')) =="

[[ "$SKIP_NOTARIZE" == "1" ]] && { echo "SKIP_NOTARIZE=1，止于签名 DMG"; exit 0; }

# ---------- 4) 公证 + staple + 验收 ----------
xcrun notarytool submit "${DMG}" \
  --key "${CERTS}/AuthKey_${KEY_ID}.p8" --key-id "$KEY_ID" --issuer "$ISSUER" --wait
xcrun stapler staple "${DMG}"
spctl --assess --type open --context context:primary-signature -vv "${DMG}"
echo "== 发布就绪：${DMG}（Notarized Developer ID）=="
