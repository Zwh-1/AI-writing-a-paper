export default function SectionTabs<K extends string>({
  id,
  label,
  tabs,
  value,
  onChange,
}: {
  id: string;
  label: string;
  tabs: readonly { id: K; label: string; count?: number }[];
  value: K;
  onChange: (value: K) => void;
}) {
  return (
    <div className="section-tabs" role="tablist" aria-label={label}>
      {tabs.map((tab, index) => (
        <button
          type="button"
          key={tab.id}
          id={id + "-tab-" + tab.id}
          role="tab"
          aria-selected={value === tab.id}
          aria-controls={id + "-panel-" + tab.id}
          tabIndex={value === tab.id ? 0 : -1}
          onClick={() => onChange(tab.id)}
          onKeyDown={(event) => {
            const next =
              event.key === "ArrowRight"
                ? (index + 1) % tabs.length
                : event.key === "ArrowLeft"
                  ? (index + tabs.length - 1) % tabs.length
                  : event.key === "Home"
                    ? 0
                    : event.key === "End"
                      ? tabs.length - 1
                      : null;
            if (next === null) return;
            event.preventDefault();
            onChange(tabs[next].id);
            requestAnimationFrame(() =>
              document.getElementById(id + "-tab-" + tabs[next].id)?.focus(),
            );
          }}
        >
          {tab.label}
          {tab.count !== undefined && <small>{tab.count}</small>}
        </button>
      ))}
    </div>
  );
}
