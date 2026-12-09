import { ElMessage } from "element-plus";
import { withErrorToast } from "@aria/shared";

/**
 * 管理端统一操作反馈：
 * - 成功：可选 ElMessage.success；
 * - 失败：ElMessage.error + 可选同步顶栏状态（emit("status", msg, true)）；
 * - 返回 null 表示失败，调用方据此短路后续逻辑。
 * 约定：即时增删改用本封装；页面首屏加载态用 StateView；持久状态用顶栏状态区。
 */
export function useAdminAction() {
  async function run<T>(
    fn: () => Promise<T>,
    opts?: {
      success?: string;
      fallback?: string;
      onStatus?: (message: string, error?: boolean) => void;
    },
  ): Promise<T | null> {
    try {
      const result = await withErrorToast(
        fn,
        (message) => {
          ElMessage.error(message);
          opts?.onStatus?.(message, true);
        },
        opts?.fallback,
      );
      if (result !== null && opts?.success) ElMessage.success(opts.success);
      return result;
    } catch {
      // withErrorToast 已在 onError 内消费异常；此处兜底防御
      return null;
    }
  }
  return { run };
}
