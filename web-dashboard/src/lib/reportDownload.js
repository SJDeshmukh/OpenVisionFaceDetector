const safeDownloadName = (value, fallback) => {
  const candidate = String(value || '').replace(/[\\/:*?"<>|\r\n]/g, '_').trim();
  return candidate || fallback;
};

export const saveReportResponse = (response, fallbackName) => {
  const disposition = response?.headers?.['content-disposition'] || '';
  const encodedMatch = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  const plainMatch = disposition.match(/filename="?([^";]+)"?/i);
  let serverName = '';
  try {
    serverName = decodeURIComponent(encodedMatch?.[1] || plainMatch?.[1] || '');
  } catch {
    serverName = plainMatch?.[1] || '';
  }

  const blob = response.data instanceof Blob
    ? response.data
    : new Blob([response.data], { type: response?.headers?.['content-type'] || 'application/octet-stream' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = safeDownloadName(serverName, fallbackName);
  anchor.style.display = 'none';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
};

export const reportDownloadError = async (error, fallback) => {
  const responseData = error?.response?.data;
  if (responseData instanceof Blob) {
    try {
      const text = await responseData.text();
      const contentType = error?.response?.headers?.['content-type'] || '';
      if (contentType.includes('json')) {
        const parsed = JSON.parse(text);
        return parsed?.error || parsed?.message || fallback;
      }
      return text.trim() || fallback;
    } catch {
      return fallback;
    }
  }
  return responseData?.error || responseData?.message || fallback;
};
