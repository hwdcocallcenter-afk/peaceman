import { Component, ErrorInfo, ReactNode } from "react";

interface Props { children: ReactNode; fallback?: (error: Error, reset: () => void) => ReactNode; resetKey?: unknown }
interface State { error: Error | null; key: unknown }

/** Catches a crash while drawing a page and shows a message instead of an empty screen. Without it, one bad value unmounts the
 *  whole application. It records only the error type and message in the console, never any data from the page. */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null, key: this.props.resetKey };
  static getDerivedStateFromError(error: Error): Partial<State> { return { error }; }
  static getDerivedStateFromProps(p: Props, s: State): Partial<State> | null { return p.resetKey !== s.key ? { error: null, key: p.resetKey } : null; }
  componentDidCatch(error: Error, info: ErrorInfo) { console.error(`A page crashed while drawing: ${error.name}: ${error.message}`, info.componentStack?.split("\n")[1]?.trim()); }
  reset = () => this.setState({ error: null });
  render() {
    if (!this.state.error) return this.props.children;
    if (this.props.fallback) return this.props.fallback(this.state.error, this.reset);
    return (
      <div className="panel" role="alert">
        <h3>This page could not be drawn</h3>
        <p>Something unexpected went wrong while showing it. The rest of the application is fine.</p>
        <p className="muted"><small>{this.state.error.name}: {this.state.error.message}</small></p>
        <div className="row"><button onClick={this.reset}>Try again</button><button className="ghost" onClick={() => window.location.reload()}>Reload the page</button></div>
      </div>
    );
  }
}
