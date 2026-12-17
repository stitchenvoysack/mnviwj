/** 主要发现旁边的注意事项：先给两条，其余折叠。 */
export function Notes({ items }: { items: string[] }) {
  if (!items.length) return null;
  return (
    <div className="notes" role="note">
      <b>注意</b>
      <div>
        {items.slice(0, 2).map((t) => <p key={t}>{t}</p>)}
        {items.length > 2 && (
          <details>
            <summary>另外 {items.length - 2} 条</summary>
            {items.slice(2).map((t) => <p key={t}>{t}</p>)}
          </details>
        )}
      </div>
    </div>
  );
}
