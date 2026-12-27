import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Drawer,
  Fieldset,
  Input,
  Menu,
  Modal,
  Overlay,
  Paper,
  Popover,
  SegmentedControl,
  Table,
  Tabs,
  Text,
  Title,
  Combobox,
  type MantineThemeComponents,
} from '@mantine/core';
import classes from './components.module.css';

const camel = (value: string) => value.replace(/-(\w)/g, (_, ch: string) => ch.toUpperCase());
const cx = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(' ');
const variantClass = (prefix: string, variant: string | undefined) =>
  variant && variant !== 'default'
    ? (classes as Record<string, string>)[camel(prefix ? `${prefix}-${variant}` : variant)]
    : undefined;

// Component defaults, variants and sizes. Variants are looked up by name in components.module.css:
// <Paper variant="row" | "list" | "court-panel" | "dashed">, <Text variant="eyebrow" | "score" | "score-xl" | "mono">.
export const components: MantineThemeComponents = {
  Button: Button.extend({
    defaultProps: { fw: 600 },
    classNames: { root: classes.button, inner: classes.buttonInner, label: classes.buttonLabel },
  }),
  ActionIcon: ActionIcon.extend({
    defaultProps: { variant: 'subtle', color: 'gray' },
    // At the default interface size (95 %) Mantine's `sm` is 21 px: a tap target needs 24 px.
    vars: (_theme, props) => ({ root: props.size === 'sm' ? { '--ai-size': '1.625rem' } : {} }),
  }),
  Alert: Alert.extend({
    defaultProps: { radius: 'md' },
    classNames: {
      root: classes.alert,
      icon: classes.alertIcon,
      message: classes.alertMessage,
      body: classes.alertBody,
      title: classes.alertTitle,
    },
  }),
  // A browser never makes a fieldset narrower than its content: allow it, or large text widens the page.
  Fieldset: Fieldset.extend({ classNames: { root: classes.fieldset } }),
  Badge: Badge.extend({ defaultProps: { size: 'sm', tt: 'none', radius: 'xl', fw: 600 } }),
  // Surfaces are bordered but flat; only floating layers cast a shadow.
  Paper: Paper.extend({
    defaultProps: { withBorder: true, radius: 'lg', shadow: undefined },
    classNames: (_theme, props) => ({
      root: cx(classes.paper, variantClass('paper', props.variant)),
    }),
  }),
  Card: Card.extend({
    defaultProps: { withBorder: true, radius: 'lg' },
    classNames: { root: classes.paper },
  }),
  Modal: Modal.extend({
    defaultProps: { radius: 'lg', centered: true },
    classNames: { content: classes.surface, header: classes.surface, overlay: classes.overlay },
  }),
  Drawer: Drawer.extend({
    classNames: { content: classes.surface, header: classes.surface, overlay: classes.overlay },
  }),
  Overlay: Overlay.extend({ classNames: { root: classes.overlay } }),
  // Every dropdown (menus, selects, popovers) is placed against the viewport. Placed against the page,
  // the one frame before it is measured counts as page content, and a phone widens the whole page to
  // fit it: the header's right side and the dropdown itself end up off-screen.
  Popover: Popover.extend({
    defaultProps: { floatingStrategy: 'fixed' },
    classNames: { dropdown: classes.surface },
  }),
  Menu: Menu.extend({
    defaultProps: { floatingStrategy: 'fixed' },
    classNames: { dropdown: classes.surface },
  }),
  Combobox: Combobox.extend({
    defaultProps: { floatingStrategy: 'fixed' },
    classNames: { dropdown: classes.surface },
  }),
  Input: Input.extend({ classNames: { input: classes.input } }),
  SegmentedControl: SegmentedControl.extend({
    classNames: { root: classes.segmentedRoot, indicator: classes.segmentedIndicator },
  }),
  Table: Table.extend({
    classNames: { table: classes.table, thead: classes.thead, th: classes.th, td: classes.td },
  }),
  Tabs: Tabs.extend({ classNames: { tab: classes.tab, list: classes.tabList } }),
  Title: Title.extend({
    classNames: (_theme, props) => ({
      root: cx(classes.title, (classes as Record<string, string>)[`h${props.order ?? 1}`]),
    }),
  }),
  Text: Text.extend({
    classNames: (_theme, props) => ({ root: variantClass('', props.variant) }),
  }),
};
