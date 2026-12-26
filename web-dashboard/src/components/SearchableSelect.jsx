import { Children, Fragment, isValidElement, useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown, Search } from 'lucide-react';

const textContent = (node) => Children.toArray(node).map((child) => {
  if (typeof child === 'string' || typeof child === 'number') return String(child);
  return isValidElement(child) ? textContent(child.props.children) : '';
}).join('');

const optionRecords = (children, group = '') => Children.toArray(children).flatMap((child) => {
  if (!isValidElement(child)) return [];
  if (child.type === Fragment) return optionRecords(child.props.children, group);
  if (child.type === 'optgroup') {
    return optionRecords(child.props.children, textContent(child.props.label));
  }
  if (child.type !== 'option') return [];
  const label = textContent(child.props.children).trim();
  return [{
    value: String(child.props.value ?? label),
    label,
    disabled: Boolean(child.props.disabled),
    group,
  }];
});

const SearchableSelect = ({
  children,
  value = '',
  onChange,
  className = '',
  disabled = false,
  required = false,
  name,
  id,
  'aria-label': ariaLabel,
  title,
  style,
}) => {
  const generatedId = useId();
  const inputId = id || `searchable-select-${generatedId.replace(/:/g, '')}`;
  const listboxId = `${inputId}-options`;
  const rootRef = useRef(null);
  const inputRef = useRef(null);
  const menuRef = useRef(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(0);
  const [menuPosition, setMenuPosition] = useState(null);
  const options = useMemo(() => optionRecords(children), [children]);
  const normalizedValue = String(value ?? '');
  const selected = options.find((option) => option.value === normalizedValue);
  const filteredOptions = useMemo(() => {
    const term = query.trim().toLocaleLowerCase().slice(0, 200);
    if (!term) return options;
    return options.filter((option) => `${option.group} ${option.label}`.toLocaleLowerCase().includes(term));
  }, [options, query]);

  const positionMenu = () => {
    const rect = rootRef.current?.getBoundingClientRect();
    if (!rect) return;
    const viewportPadding = 8;
    const availableWidth = Math.max(0, window.innerWidth - (viewportPadding * 2));
    const minMenuWidth = Math.min(Math.max(rect.width, 240), availableWidth);
    const measuredWidth = menuRef.current?.getBoundingClientRect().width || minMenuWidth;
    const effectiveWidth = Math.min(Math.max(minMenuWidth, measuredWidth), availableWidth);
    const availableBelow = Math.max(0, window.innerHeight - rect.bottom - 12);
    const availableAbove = Math.max(0, rect.top - 12);
    const openAbove = availableBelow < 180 && availableAbove > availableBelow;
    const availableHeight = openAbove ? availableAbove : availableBelow;
    setMenuPosition({
      left: Math.max(viewportPadding, Math.min(rect.left, window.innerWidth - effectiveWidth - viewportPadding)),
      top: openAbove ? undefined : rect.bottom + 4,
      bottom: openAbove ? window.innerHeight - rect.top + 4 : undefined,
      minWidth: minMenuWidth,
      width: 'max-content',
      maxWidth: availableWidth,
      maxHeight: Math.max(48, Math.min(320, availableHeight)),
    });
  };

  const closeMenu = () => {
    setOpen(false);
    setQuery('');
  };

  useEffect(() => {
    if (!open) return undefined;
    positionMenu();
    const raf = requestAnimationFrame(() => positionMenu());
    const reposition = () => positionMenu();
    const closeOnOutsideClick = (event) => {
      if (!rootRef.current?.contains(event.target) && !menuRef.current?.contains(event.target)) {
        closeMenu();
      }
    };
    window.addEventListener('resize', reposition);
    window.addEventListener('scroll', reposition, true);
    document.addEventListener('mousedown', closeOnOutsideClick);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener('resize', reposition);
      window.removeEventListener('scroll', reposition, true);
      document.removeEventListener('mousedown', closeOnOutsideClick);
    };
  }, [open, filteredOptions.length]);

  useEffect(() => {
    if (activeIndex >= filteredOptions.length) setActiveIndex(0);
  }, [activeIndex, filteredOptions.length]);

  const openMenu = () => {
    if (disabled) return;
    setOpen(true);
    setQuery('');
    const selectedIndex = options.findIndex((option) => option.value === normalizedValue);
    setActiveIndex(Math.max(0, selectedIndex));
  };

  const choose = (option) => {
    if (!option || option.disabled) return;
    onChange?.({
      target: { value: option.value, name: name || '' },
      currentTarget: { value: option.value, name: name || '' },
    });
    closeMenu();
  };

  const handleKeyDown = (event) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      closeMenu();
      return;
    }
    if (!open && ['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(event.key)) {
      event.preventDefault();
      openMenu();
      return;
    }
    if (!open) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (filteredOptions.length === 0) return;
      const direction = event.key === 'ArrowDown' ? 1 : -1;
      let next = activeIndex;
      for (let attempts = 0; attempts < filteredOptions.length; attempts += 1) {
        next = (next + direction + filteredOptions.length) % filteredOptions.length;
        if (!filteredOptions[next]?.disabled) break;
      }
      setActiveIndex(next);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      choose(filteredOptions[activeIndex]);
    }
  };

  return (
    <div
      ref={rootRef}
      className={`relative min-w-0 max-w-full ${className} ${disabled ? 'cursor-not-allowed opacity-60' : open ? 'cursor-text' : 'cursor-pointer'} ${open ? 'ring-2 ring-blue-500/20' : ''}`}
      style={style}
      title={title || selected?.label || undefined}
    >
      {open && <Search size={15} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-blue-500" />}
      <input
        ref={inputRef}
        id={inputId}
        type="text"
        role="combobox"
        aria-label={ariaLabel || selected?.label || 'Select option'}
        aria-expanded={open}
        aria-controls={listboxId}
        aria-haspopup="listbox"
        aria-autocomplete="list"
        aria-activedescendant={open && filteredOptions[activeIndex] ? `${listboxId}-${activeIndex}` : undefined}
        autoComplete="off"
        disabled={disabled}
        value={open ? query : (selected?.label || '')}
        placeholder={selected?.label || 'Select or search'}
        onFocus={openMenu}
        onClick={() => {
          if (!open) openMenu();
        }}
        onChange={(event) => {
          setQuery(event.target.value.slice(0, 200));
          setActiveIndex(0);
          if (!open) setOpen(true);
        }}
        onKeyDown={handleKeyDown}
        className={`searchable-select-input w-full min-w-0 border-0 !bg-transparent py-0 pr-7 text-inherit outline-none placeholder:text-slate-400 disabled:cursor-not-allowed ${open ? 'pl-6' : 'pl-0 cursor-pointer'}`}
      />
      <button
        type="button"
        tabIndex={-1}
        disabled={disabled}
        aria-label={open ? 'Close options' : 'Open options'}
        onMouseDown={(event) => event.preventDefault()}
        onClick={(event) => {
          event.stopPropagation();
          if (open) closeMenu();
          else openMenu();
        }}
        className="absolute right-1 top-1/2 flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-md text-slate-400 transition-colors hover:bg-slate-100 hover:text-slate-600 disabled:pointer-events-none"
      >
        <ChevronDown size={16} className={`transition-transform duration-150 ${open ? 'rotate-180' : ''}`} />
      </button>

      <select
        tabIndex={-1}
        aria-hidden="true"
        name={name}
        required={required}
        disabled={disabled}
        value={normalizedValue}
        onChange={() => {}}
        onInvalid={() => {
          inputRef.current?.focus();
          openMenu();
        }}
        className="pointer-events-none absolute inset-0 h-full w-full opacity-0"
      >
        {children}
      </select>

      {open && menuPosition && createPortal(
        <div
          ref={menuRef}
          id={listboxId}
          role="listbox"
          aria-label={ariaLabel || 'Options'}
          className="fixed z-[10000] overflow-y-auto rounded-xl border p-1.5 text-sm shadow-2xl"
          style={{
            ...menuPosition,
            backgroundColor: 'var(--bg-card, #fff)',
            borderColor: 'var(--border-card, #e2e8f0)',
            color: 'var(--text-primary, #334155)',
          }}
        >
          {filteredOptions.length === 0 ? (
            <div className="px-3 py-3 text-center text-slate-500">No matching options</div>
          ) : filteredOptions.map((option, index) => {
            const isSelected = option.value === normalizedValue;
            const isActive = index === activeIndex;
            const showGroup = option.group && option.group !== filteredOptions[index - 1]?.group;
            return (
              <Fragment key={`${option.group}:${option.value}:${index}`}>
                {showGroup && <div className="px-3 pb-1 pt-2 text-[11px] font-semibold uppercase tracking-wide text-slate-400">{option.group}</div>}
                <button
                  id={`${listboxId}-${index}`}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  disabled={option.disabled}
                  onMouseEnter={() => setActiveIndex(index)}
                  onMouseDown={(event) => {
                    event.preventDefault();
                    event.stopPropagation();
                  }}
                  onClick={(event) => {
                    event.stopPropagation();
                    choose(option);
                  }}
                  className={`flex w-full items-start justify-between gap-3 rounded-lg px-3 py-2 text-left transition-colors ${isActive ? 'bg-blue-50 text-blue-700' : 'hover:bg-slate-50'} ${option.disabled ? 'cursor-not-allowed opacity-45' : ''}`}
                >
                  <span className="whitespace-normal break-words leading-snug">{option.label || 'None'}</span>
                  {isSelected && <Check size={15} className="mt-0.5 shrink-0 text-blue-600" />}
                </button>
              </Fragment>
            );
          })}
        </div>,
        document.body,
      )}
    </div>
  );
};

export default SearchableSelect;
