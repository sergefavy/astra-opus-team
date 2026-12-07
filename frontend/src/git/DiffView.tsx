export function classifyLine(line: string): "add" | "del" | "hunk" | "" {
  if (line.startsWith("+++") || line.startsWith("---")) return "";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  if (line.startsWith("@@")) return "hunk";
  return "";
}

export function DiffView({ text }: { text: string }) {
  return (
    <div className="diff">
      {text.split("\n").map((line, i) => (
        <div key={i} className={classifyLine(line)}>{line || " "}</div>
      ))}
    </div>
  );
}
