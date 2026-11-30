// 生产站单次最多生成的页数。
//
// 这个上限在 25bad47（"feat: 主站最多一次十页"）里定为 10，界面提示、弹窗和截断都用它。
// 后来 ee944c8c（"fix: rm zip"）把它改成了 15，只有截断跟着变、文案没动，于是用户被告知
// 「最多 10 页」却拿到 15 页（issue #72）。抽成一个常量，让三处共用一个来源。
export const MAX_PAGES = 10;

// 预计页数是否超过上限；只有超过时才需要弹窗确认。
export function exceedsPageLimit(estimatedPages) {
  return estimatedPages > MAX_PAGES;
}

// 页面尺寸/边距可能来自输入框、localStorage 或工具参数，类型不一定是数字。
// 0 是合法边距，不能像 `parseInt(x) || 50` 那样被当成缺省值。
export function pageMetric(value, fallback) {
  if (value === null || value === undefined || value === "") return fallback;
  const parsed = typeof value === "number" ? value : parseInt(value, 10);
  return Number.isFinite(parsed) ? parsed : fallback;
}

// 一页能放多少字。estimatePageCount 与截断逻辑共用，避免两处公式漂移。
export function pageCapacity({
  width,
  height,
  fontSize,
  lineSpacing,
  marginTop,
  marginBottom,
  marginLeft,
  marginRight,
}) {
  // 宽高、字号、行距为 0 没有意义，沿用原来的缺省值；边距 0 有效，必须保留
  // 2026-11-30：2481 / 3507 必须与 backend/app.py 的 AUTO_PAGE_DEFAULT_WIDTH /
  // AUTO_PAGE_MAX_HEIGHT 保持一致 —— 宽高留空时后端按这对值自动裁切并分页，
  // 页数估算与 10 页截断也按它们计算，改一处要同步改另一处。
  const pageWidth = parseInt(width, 10) || 2481;
  const explicitHeight = parseInt(height, 10) || 0;
  const fontSizeValue = parseInt(fontSize, 10) || 20;
  const lineSpacingValue = parseInt(lineSpacing, 10) || 30;
  const top = pageMetric(marginTop, 50);
  const bottom = pageMetric(marginBottom, 50);
  const left = pageMetric(marginLeft, 50);
  const right = pageMetric(marginRight, 50);

  // 高度留空时后端按内容自动裁切，且至少能放下第一行（下限 = 上边距 + 行距 + 下边距）。
  // 页数估算也按这个下限算，否则边距很大时可用高度会变成负数，
  // 把本来能生成的一行短文本误判成「放不下」。显式高度保持不变。
  const pageHeight = explicitHeight
    ? explicitHeight
    : Math.max(3507, top + lineSpacingValue + bottom);

  const usableWidth = pageWidth - left - right;
  const usableHeight = pageHeight - top - bottom;
  const avgCharWidth = fontSizeValue * 0.8;
  const charsPerLine = Math.floor(usableWidth / avgCharWidth);
  const linesPerPage = Math.floor(usableHeight / lineSpacingValue);
  return { charsPerLine, linesPerPage, charsPerPage: charsPerLine * linesPerPage };
}

export function estimatePageCount(text, options) {
  if (!text || text.length === 0) return 0;
  const { charsPerLine, linesPerPage } = pageCapacity(options);
  if (!Number.isFinite(charsPerLine) || charsPerLine <= 0 || !Number.isFinite(linesPerPage) || linesPerPage <= 0) {
    // 页面放不下任何字时返回 Infinity，调用方的超额判断会直接拦截
    return Infinity;
  }
  // 显式换行会强制另起一行；每个片段再按每行字符数折算占用的行数
  let totalLines = 0;
  for (const segment of String(text).split("\n")) {
    totalLines += Math.max(1, Math.ceil(segment.length / charsPerLine));
  }
  return Math.ceil(totalLines / linesPerPage);
}

// 按"实际行数"截断：显式换行和自动换行都占行，和 estimatePageCount 用同一套口径。
export function truncateTextToPages(text, maxPages, options) {
  if (!text) return text;
  const { charsPerLine, linesPerPage } = pageCapacity(options);
  if (!Number.isFinite(charsPerLine) || charsPerLine <= 0 || !Number.isFinite(linesPerPage) || linesPerPage <= 0) {
    return text;
  }

  const maxLines = linesPerPage * maxPages;
  let usedLines = 0;
  const kept = [];
  for (const segment of String(text).split("\n")) {
    const remaining = maxLines - usedLines;
    if (remaining <= 0) break;
    const lines = Math.max(1, Math.ceil(segment.length / charsPerLine));
    if (lines <= remaining) {
      kept.push(segment);
      usedLines += lines;
      continue;
    }
    // 这一段放不下：只保留剩余行数能容纳的字符
    kept.push(segment.slice(0, remaining * charsPerLine));
    usedLines = maxLines;
    break;
  }
  return kept.join("\n");
}

// 页数限制弹窗的文案。提到页数的地方一律从 MAX_PAGES 取，
// 免得哪天再改上限时又只改了截断、忘了文案。
export function buildPageLimitDialog(estimatedPages) {
  return {
    title: "页数限制提醒",
    html: `
            <div style="text-align: left; line-height: 1.6;">
              <p><strong>检测到您的文本预计会生成 ${estimatedPages} 页</strong></p>
              <p>由于服务器资源限制，在 <strong>handwrite.14790897.xyz</strong> 网站上单次最多只能生成 <strong>${MAX_PAGES}页</strong>。</p>
              <p>如果您选择继续：</p>
              <ul style="margin: 10px 0; padding-left: 20px;">
                <li>系统将只生成前 ${MAX_PAGES} 页内容</li>
                <li>超出部分将被自动截断</li>
                <li>建议您分批处理长文本</li>
              </ul>
              <p style="color: #666; font-size: 14px;">
                💡 提示：您可以将长文本分成多个部分，分别生成，或者自行搭建本项目来处理更长的文本
              </p>
              <p style="color: #888; font-size: 12px; margin-top: 10px;">
                注：此限制仅适用于 handwrite.14790897.xyz 网站
              </p>
            </div>
          `,
    confirmText: `继续生成（前${MAX_PAGES}页）`,
    fallbackConfirmText: `检测到您的文本预计会生成 ${estimatedPages} 页。\n\n由于服务器资源限制，在 handwrite.14790897.xyz 网站上单次最多只能生成 ${MAX_PAGES}页。\n\n是否继续生成前${MAX_PAGES}页？`,
  };
}
