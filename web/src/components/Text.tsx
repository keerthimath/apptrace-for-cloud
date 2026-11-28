// Text from the data never carries HTML; a span in `backticks` is shown as code.
export function Text({ children }: { children: string }) {
  const parts = children.split('`');
  return <>{parts.map((p, i) => (i % 2 ? <code key={i}>{p}</code> : p))}</>;
}
