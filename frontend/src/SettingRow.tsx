import { cloneElement, useId, type ReactElement, type ReactNode } from "react";

import Icon, { type IconName } from "./Icon";

export const SettingIcon = Icon;

/** 普通容器：用于更新面板 / 支持面板 / 桌面分身，保持原来的无边框分组。 */
export function SettingGroup({ children }: { children: ReactNode }) {
  return <div className="setting-group">{children}</div>;
}

/** 可折叠组：设置页用来收纳同类设置项，单开手风琴。 */
export function CollapsibleSettingGroup({
  id,
  icon,
  title,
  count,
  summary,
  open,
  onToggle,
  children,
}: {
  id: string;
  icon: IconName;
  title: ReactNode;
  count: number;
  summary?: ReactNode;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  return <section className={`settings-group${open ? " is-open" : ""}`} id={`settings-group-${id}`}>
    <button
      type="button"
      className="settings-group-head"
      aria-expanded={open}
      aria-controls={`settings-group-${id}-body`}
      onClick={onToggle}
    >
      <Icon name={icon} />
      <span className="settings-group-name">{title}</span>
      <span className="settings-group-count">{count}</span>
      <span className="settings-group-summary">{!open && summary}</span>
      <svg className="settings-group-chevron" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
        <path d="M6 9l6 6 6-6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </button>
    <div id={`settings-group-${id}-body`} className="settings-group-body" hidden={!open}>
      {children}
    </div>
  </section>;
}

export default function SettingRow({ icon, title, description, children }: {
  icon: IconName; title: ReactNode; description: ReactNode; language: "zh-CN" | "en-US";
  children: ReactElement<{
    type?: string; checked?: boolean; "data-iva-control"?: string;
    "aria-labelledby"?: string; "aria-describedby"?: string;
  }>;
}) {
  const id = useId();
  // 原生复选框与新的 Radix Switch 都按「开关」排版（setting-toggle 只负责间距）。
  const toggle = children.props.type === "checkbox" || children.props["data-iva-control"] === "switch";
  const control = cloneElement(children, { "aria-labelledby": `${id}-title`, "aria-describedby": `${id}-description` });
  return <div className="setting-row">
    <SettingIcon name={icon} />
    <div className="setting-copy"><span id={`${id}-title`} className="setting-title">{title}</span><span id={`${id}-description`} className="setting-description">{description}</span></div>
    <div className={`setting-control${toggle ? " setting-toggle" : ""}`}>
      {control}
    </div>
  </div>;
}
