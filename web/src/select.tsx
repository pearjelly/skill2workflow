import type { JSX } from "preact";

type Options = readonly (string | readonly [value: string, label: string])[];
type Attributes = Pick<JSX.IntrinsicElements["select"], "value" | "required" | "disabled" | "aria-label">;

export function Select({ options, placeholder, change, ...attributes }: Attributes & {
  options: Options;
  placeholder?: string;
  change: (value: string) => void;
}) {
  return <select {...attributes} onChange={event => change(event.currentTarget.value)}>
    {placeholder !== undefined && <option value="">{placeholder}</option>}
    {options.map(option => {
      const [value, label] = typeof option === "string" ? [option, option] : option;
      return <option key={value} value={value}>{label}</option>;
    })}
  </select>;
}
