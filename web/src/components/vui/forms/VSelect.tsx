import { useContext, type Key, type ReactNode } from "react";

import { type VuiDensity } from "../renderers/shared/buttonVariants";
import {
  ShadcnSelect,
  type ShadcnSelectOption,
} from "../renderers/shadcn/ShadcnSelect";

import { FieldRowIdContext } from "./fieldRowContext";

export type VSelectOption = {
  id: string | number;
  label: ReactNode;
  description?: ReactNode;
  disabled?: boolean;
};

export type VSelectProps = {
  density?: VuiDensity;
  options: VSelectOption[];
  placeholder?: string;
  className?: string;
  "data-vui"?: string;
  "aria-label"?: string;
  /** Controlled selection (HeroUI-era). */
  selectedKey?: Key | null;
  /** Uncontrolled initial selection (HeroUI-era). */
  defaultSelectedKey?: Key | null;
  onSelectionChange?: (key: Key | null) => void;
  isDisabled?: boolean;
  disabled?: boolean;
  name?: string;
  id?: string;
  "aria-invalid"?: boolean;
  "aria-required"?: boolean;
  "aria-describedby"?: string;
};

/**
 * Product select API. Implementation is Radix/shadcn Select (portal list).
 * Keeps selectedKey/onSelectionChange for existing call sites.
 * Dense native select remains available as VNativeSelect.
 * Prefer VStringSelect (this API) for form/config surfaces.
 */
export function VSelect({
  density = "compact",
  options,
  placeholder = "Select",
  className,
  "data-vui": dataVui,
  "aria-label": ariaLabel,
  selectedKey,
  defaultSelectedKey,
  onSelectionChange,
  isDisabled,
  disabled,
  name,
  id,
  "aria-invalid": invalid,
  "aria-required": required,
  "aria-describedby": describedBy,
}: VSelectProps) {
  const fieldId = useContext(FieldRowIdContext);
  const shadcnOptions: ShadcnSelectOption[] = options.map((option) => ({
    id: option.id,
    label: option.label,
    description: option.description,
    disabled: option.disabled,
  }));

  return (
    <span className={["inline-flex w-full min-w-0", className].filter(Boolean).join(" ")} data-vui="select-shell">
      <ShadcnSelect
        density={density}
        options={shadcnOptions}
        placeholder={placeholder}
        selectedKey={selectedKey}
        defaultSelectedKey={defaultSelectedKey}
        onSelectionChange={onSelectionChange}
        isDisabled={isDisabled}
        disabled={disabled}
        data-vui={dataVui ?? "select"}
        aria-label={ariaLabel}
        name={name}
        id={id ?? fieldId}
        aria-invalid={invalid}
        aria-required={required}
        aria-describedby={describedBy}
      />
    </span>
  );
}
