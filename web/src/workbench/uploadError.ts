/** 附件上传失败 → 给人话提示（上传接口 502/503/504 或业务码） */
export function attachmentErrorText(e: any): string {
  const code = String(e?.code || '')
  const known = [
    'UPLOAD_AUTH_FAILED', 'UPLOAD_UNAVAILABLE', 'UPLOAD_TIMEOUT', 'UPLOAD_NOT_CONFIGURED',
    'UPLOAD_BAD_GATEWAY', 'UPLOAD_BAD_RESPONSE', 'UPLOAD_FAILED', 'FILE_TOO_LARGE', 'EMPTY_FILE',
  ].includes(code)
  const upErr = e?.status === 503 || e?.status === 504 || known
  return upErr
    ? `附件没能上传：${e?.message || '文件服务暂时不可用，请稍后重试'}`
    : `附件没能上传：${e?.message || '请稍后重试'}`
}
