import type { JSX } from "preact";

type Options = readonly (string | readonly [value: string, label: string])[];
type Attributes = Pick<JSX.IntrinsicElements["select"], "required" | "disabled" | "aria-label">;

type Selection = { value: string; change: (value: string) => void }
  | { defaultValue: string; change?: never };

export function Select({ options, placeholder, change, ...attributes }: Attributes & Selection & {
  options: Options;
  placeholder?: string;
}) {
  return <select {...attributes} onChange={change && (event => change(event.currentTarget.value))}>
    {placeholder !== undefined && <option value="">{placeholder}</option>}
    {options.map(option => {
      const [value, label] = typeof option === "string" ? [option, option] : option;
      return <option key={value} value={value}>{label}</option>;
    })}
  </select>;
}
