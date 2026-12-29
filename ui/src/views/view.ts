export interface View {
  title: string;
  subtitle: string;
  mount(container: HTMLElement): void;
  refresh(): Promise<void>;
}
