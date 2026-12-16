// Match the server's character bounds. The common-password list stays on the server.
export function evaluatePasswordStrength(pw: string, username = ''): { tier: 0 | 1 | 2 | 3; zh: string; en: string } {
  if (!pw) return { tier: 0, zh: '使用 8–128 个字符', en: 'Use 8–128 characters' };
  const length = Array.from(pw).length;
  if (length < 8) {
    return { tier: 1, zh: `还差 ${8 - length} 个字符`, en: `${8 - length} more characters needed` };
  }
  if (length > 128) return { tier: 1, zh: '最多 128 个字符', en: 'Use at most 128 characters' };

  const folded = pw.trim().toLowerCase();
  if (new Set(folded).size <= 1) {
    return { tier: 1, zh: '请使用不同的字符', en: 'Use more than one distinct character' };
  }
  if (folded === username.trim().toLowerCase()) {
    return { tier: 1, zh: '密码不能与用户名相同', en: 'Choose a password different from your username' };
  }

  return {
    tier: length >= 12 && new Set(pw).size >= 6 ? 3 : 2,
    zh: `${length} 个字符 · 提交时检查常见弱密码`,
    en: `${length} characters · Checked against common passwords on submit`,
  };
}
