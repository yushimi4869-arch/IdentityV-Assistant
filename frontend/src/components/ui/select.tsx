import * as SelectPrimitive from "@radix-ui/react-select";
import { Check, ChevronDown } from "lucide-react";
import { Children, isValidElement, type ReactElement, type ReactNode } from "react";

import { cn } from "../../lib/utils";

type OptionProps = { value?: string | number; disabled?: boolean; children?: ReactNode };

/** 原生 <option> 没写 value 时浏览器用文本当值，这里保持同样的语义。 */
export function optionValue(item: ReactElement<OptionProps>) {
  const raw = item.props.value;
  if (raw !== undefined && raw !== null) return String(raw);
  return Children.toArray(item.props.children)
    .filter((child): child is string | number => typeof child === "string" || typeof child === "number")
    .join("");
}

export interface SettingSelectProps {
  value: string | number;
  onValueChange: (value: string) => void;
  /** 沿用原有写法：子元素是原生 <option>，内部映射成 Radix 选项。 */
  children: ReactNode;
  className?: string;
  disabled?: boolean;
  "aria-labelledby"?: string;
  "aria-describedby"?: string;
}

/** 设置页下拉：Radix 无头原语 + 令牌化外观，替换原生 <select>（系统弹层无法跟随主题）。 */
export function SettingSelect({
  value,
  onValueChange,
  children,
  className,
  disabled,
  ...aria
}: SettingSelectProps) {
  const items = Children.toArray(children).filter(isValidElement) as ReactElement<OptionProps>[];
  return (
    <SelectPrimitive.Root value={String(value)} onValueChange={onValueChange} disabled={disabled}>
      <SelectPrimitive.Trigger className={cn("ui-select-trigger", className)} {...aria}>
        <SelectPrimitive.Value />
        <SelectPrimitive.Icon asChild>
          <ChevronDown className="ui-select-icon" size={14} aria-hidden="true" />
        </SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>
      <SelectPrimitive.Portal>
        <SelectPrimitive.Content className="ui-select-content" position="popper" sideOffset={4}>
          <SelectPrimitive.Viewport className="ui-select-viewport">
            {items.map((item) => {
              const value = optionValue(item);
              return (
                <SelectPrimitive.Item
                  key={value}
                  value={value}
                  disabled={item.props.disabled}
                  className="ui-select-item"
                >
                  <SelectPrimitive.ItemIndicator className="ui-select-item-indicator">
                    <Check size={12} aria-hidden="true" />
                  </SelectPrimitive.ItemIndicator>
                  <SelectPrimitive.ItemText>{item.props.children}</SelectPrimitive.ItemText>
                </SelectPrimitive.Item>
              );
            })}
          </SelectPrimitive.Viewport>
        </SelectPrimitive.Content>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}
