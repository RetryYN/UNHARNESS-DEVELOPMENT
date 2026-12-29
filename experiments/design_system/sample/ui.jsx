/** Small components for the fictional garden screens. Not a product library. */
import React, { createContext, useContext, useRef, useState } from "react";

const join = (...names) => names.filter(Boolean).join(" ");
export const Card = ({ className, ...props }) => <section className={join("card", className)} {...props} />;
export const CardHeader = props => <header {...props} />;
export const CardContent = props => <div className="content" {...props} />;
export const Badge = ({ variant = "neutral", ...props }) => <span className={join("badge", variant)} {...props} />;
export const Button = props => <button type="button" {...props} />;

const Selection = createContext(null);
export function Tabs({ defaultValue, children }) {
  const [value, select] = useState(defaultValue);
  return <Selection.Provider value={{ value, select }}>{children}</Selection.Provider>;
}
export function TabsList(props) {
  const list = useRef(null);
  // Arrow keys move both focus and selection, and wrap at the ends.
  const move = event => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (!step) return;
    const tabs = [...list.current.querySelectorAll('[role="tab"]')];
    const next = tabs[(tabs.indexOf(event.target) + step + tabs.length) % tabs.length];
    event.preventDefault();
    next.focus();
    next.click();
  };
  return <div role="tablist" ref={list} onKeyDown={move} {...props} />;
}
export function TabsTrigger({ value, ...props }) {
  const { value: current, select } = useContext(Selection);
  return <button type="button" role="tab" id={"tab-" + value} aria-selected={current === value}
    aria-controls={current === value ? "panel-" + value : undefined}
    tabIndex={current === value ? 0 : -1} onClick={() => select(value)} {...props} />;
}
export function TabsContent({ value, children }) {
  return useContext(Selection).value === value
    ? <div role="tabpanel" id={"panel-" + value} aria-labelledby={"tab-" + value} tabIndex={0}>{children}</div> : null;
}
