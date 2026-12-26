import type { ReactNode } from 'react'
import { Component } from 'react'
import { Button, Result } from 'antd'

/**
 * 全局错误边界（FND-02）：页面子树抛错时只替换内容区，不白屏；外壳（顶栏/侧栏）保留。
 * 用 key={location.pathname} 包在布局里，换路由后错误状态自动复位。
 */
export default class ErrorBoundary extends Component<
  { children: ReactNode; title?: string },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  componentDidCatch(error: Error, info: unknown) {
    // 留在控制台，方便报障；不弹窗、不上报
    console.error('[ErrorBoundary]', error, info)
  }

  render() {
    if (this.state.error) {
      return (
        <div className="office-error-boundary">
          <Result
            status="error"
            title={this.props.title || '这个页面出错了'}
            subTitle={this.state.error.message || '页面渲染时发生异常'}
            extra={
              <Button type="primary" onClick={() => window.location.reload()}>
                重新加载
              </Button>
            }
          />
        </div>
      )
    }
    return this.props.children
  }
}
