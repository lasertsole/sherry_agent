/**
 * Local ESLint rule: exported composable functions must declare an explicit
 * return type.
 *
 * Code-quality audit 2.4 / F8 found that `vue-tsc --noEmit` infers return
 * types and never flags missing annotations, and `strict` does not require
 * them. Enabling `@typescript-eslint/explicit-function-return-type` across the
 * whole composables tree would flag ~95 pre-existing internal helpers, so this
 * rule scopes the guard to the exact F8 contract: every top-level
 * `export function useXxx(...)` in `app/composables/use*.ts` must carry an
 * explicit return type annotation.
 *
 * @type {import('eslint').Rule.RuleModule}
 */
export default {
  meta: {
    type: 'problem',
    docs: {
      description: 'Require explicit return types on exported composable functions'
    },
    schema: [],
    messages: {
      missingReturnType: 'Exported composable "{{name}}" must declare an explicit return type (audit 2.4 / F8).'
    }
  },
  create(context) {
    return {
      'ExportNamedDeclaration > FunctionDeclaration'(node) {
        const id = node.id;
        if (!id || !/^use[A-Z]/.test(id.name)) return;
        if (!node.returnType) {
          context.report({
            node,
            messageId: 'missingReturnType',
            data: { name: id.name }
          });
        }
      }
    };
  }
};
