import { NOT_REPORTED, type SpecificationText } from "@/lib/instance-specification";

/** One specification with where it came from underneath. */
export function SpecificationValue({ value, note }: SpecificationText) {
  return (
    <span className="flex flex-col">
      <span className={value === NOT_REPORTED ? "text-muted-foreground" : "tabular-nums"}>{value}</span>
      {note ? <span className="break-words text-xs text-muted-foreground">{note}</span> : null}
    </span>
  );
}
