#!/bin/bash
# 改动聊天路径后跑这个。py_compile 只查语法，抓不到「语义改坏」——
# 本目录的几个测试就是为了抓那个。
#
# 背景：这个仓库里出现过两次「补丁本身有语义 bug 但语法检查通过」的情况
# （cap_segments 先重复、后丢字），所以不变量测试是必需品。
cd "$(dirname "$0")/.."
PY=./venv/bin/python
FAILED=0

echo "=========== 1. 语法 ==========="
$PY -m py_compile core/llm.py core/database.py core/akasha.py core/huimou_render.py \
    plugins/roleplay/handlers.py plugins/roleplay/active_chat.py \
    plugins/roleplay/huimou.py plugins/special/handlers.py && echo "py_compile OK" || FAILED=1
echo
echo "=========== 2. cap_segments 不变量：不重不丢 ==========="
$PY tests/test_capseg.py || FAILED=1
echo
echo "=========== 3. 端到端：真实 _chat() 路径 ==========="
$PY tests/test_e2e_chat.py || FAILED=1
echo
echo "=========== 4. 灰眸：切分不丢字 / 出处不被删 / 三条红线 ==========="
$PY tests/test_huimou.py || FAILED=1
echo
echo "=========== 5. 灰眸出图：出处解析 / 原文切取 / 真实渲染 ==========="
$PY tests/test_huimou_image.py || FAILED=1
echo
echo "=========== 6. 灰眸本地库：全量文本检索 ==========="
$PY tests/test_gi_corpus.py || FAILED=1
echo
echo "=========== 7. 语料抓取器：截断续读 / 限流识别 ==========="
$PY tests/test_fetch_mcp.py || FAILED=1
echo
echo "=========== 8. 百科库：覆盖率不丢字 / 至冬走 PDF ==========="
$PY tests/verify_baike.py || FAILED=1
echo
echo "=========== 9. 百科接线 & 出处解析（含全角括号文件名） ==========="
$PY tests/test_baike_wired.py || FAILED=1
echo
echo "=========== 10. 德谬歌（崩铁）：红线 / 归档边界 / 出图降级 ==========="
$PY tests/test_demiurge.py || FAILED=1
echo
if [ $FAILED -eq 0 ]; then
  echo "全部通过 ✓"
  exit 0
fi
echo "有测试失败 ✗"
exit 1
