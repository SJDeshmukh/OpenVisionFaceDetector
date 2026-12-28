import { useEffect, useRef } from 'react';


export const useRealtimeRefresh = (refresh, modules = []) => {
  const refreshRef = useRef(refresh);
  const modulesRef = useRef(modules);
  refreshRef.current = refresh;
  modulesRef.current = modules;

  useEffect(() => {
    const listener = event => {
      const allowed = modulesRef.current || [];
      const module = event.detail?.module;
      if (module !== '__reconnect__' && allowed.length && !allowed.includes(module)) return;
      refreshRef.current?.(event.detail);
    };
    window.addEventListener('openvision:data-updated', listener);
    return () => window.removeEventListener('openvision:data-updated', listener);
  }, []);
};
