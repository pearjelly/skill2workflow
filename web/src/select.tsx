import type { JSX } from "preact";
import { useMemo } from "preact/hooks";

type Options = readonly (string | readonly [value: string, label: string])[];
type Attributes = Pick<JSX.IntrinsicElements["select"], "required" | "disabled" | "aria-label">;

type Selection = { value: string; change: (value: string) => void }
  | { defaultValue: string; change?: never };

export function Select({ label, options, placeholder, change, ...attributes }: Attributes & Selection & {
  options: Options;
  label?: string;
  placeholder?: string;
}) {
  const choices = useMemo(() => options.map(option => {
    const [value, label] = typeof option === "string" ? [option, option] : option;
    return <option key={value} value={value}>{label}</option>;
  }), [options]);
  const control = <select {...attributes} onChange={change && (event => change(event.currentTarget.value))}>
    {placeholder !== undefined && <option value="">{placeholder}</option>}
    {choices}
  </select>;
  return label === undefined ? control : <label>{label}{control}</label>;
}

export function TextField({label, value, change, disabled, multiline}: {
  label: string; value: string; change(value: string): void; disabled?: boolean; multiline?: boolean;
}) {
  const props = {value, disabled, onInput: (event: Event & {currentTarget: HTMLInputElement | HTMLTextAreaElement}) =>
    change(event.currentTarget.value)};
  return <label>{label}{multiline ? <textarea {...props} /> : <input {...props} />}</label>;
}
