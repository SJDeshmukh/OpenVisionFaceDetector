import { useEffect } from 'react';

/**
 * Warns the user before refreshing or closing the tab while an upload/import is in flight.
 */
export function useUploadBeforeUnload(isUploading) {
  useEffect(() => {
    if (!isUploading) return undefined;
    const handleBeforeUnload = (e) => {
      e.preventDefault();
      e.returnValue = '';
      return '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [isUploading]);
}

export function readUploadSession(key) {
  if (!key) return null;
  try {
    const raw = sessionStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch (_) {
    return null;
  }
}

export function writeUploadSession(key, value) {
  if (!key) return;
  try {
    if (value == null) {
      sessionStorage.removeItem(key);
    } else {
      sessionStorage.setItem(key, JSON.stringify(value));
    }
  } catch (_) {
    // Ignore storage quota / private mode errors
  }
}
