# 计划：superagent 加入侧栏 + 实验性功能确认弹窗

- 建档日期：2026-12-09
- 状态：**待执行**
- 目标 1：superagent 加入左侧栏顶部 nav tab
- 目标 2：superagent 和会议两个功能标记为实验性——点击时弹"该功能是实验性功能"确认对话框，用户点"仍要使用"后才展示页面
- 非目标：不改资产库（assets tab 不是实验性）；不改会议/专家团的已有功能逻辑

---

## 0. 现状

### nav items

| id | icon | labelKey | scope | 实验性？ |
|---|---|---|---|---|
| chat | pi-comments | nav.chat | global | ❌ |
| files | pi-folder | nav.files | session | ❌ |
| meetings | pi-video | nav.meetings | global | ✅ 标记实验性 |
| assets | pi-box | nav.assets | global | ❌ |
| ~~superagent~~ | — | — | — | ❌ **不在 nav 中** |

### superagent 页面

`client/app/pages/superagent/index.vue` 存在但未注册到 nav——只能通过 URL 访问，侧栏看不到。

---

## 1. superagent 加入 nav

### 1.1 注册 nav item

```typescript
// client/app/stores/nav.ts builtinItems()

{
  id: 'superagent',
  icon: 'pi pi-bolt',  // 或 pi-sparkles / pi-microchip-ai
  labelKey: 'nav.superagent',
  component: markRaw(defineAsyncComponent(() => import('@/pages/superagent/index.vue'))),
  scope: 'global',
  experimental: true,  // 新增字段：标记实验性
},
```

### 1.2 NavItem 类型扩展

```typescript
// client/app/stores/nav.ts

interface NavItem {
  id: string
  icon: string
  labelKey: string
  component: Component
  scope: 'global' | 'session'
  badge?: () => number
  experimental?: boolean  // 新增
}
```

### 1.3 会议标记实验性

```typescript
{
  id: 'meetings',
  icon: 'pi pi-video',
  labelKey: 'nav.meetings',
  component: markRaw(defineAsyncComponent(() => import('@/pages/home/components/nav/MeetingListPanel.vue'))),
  scope: 'global',
  badge: () => useMeetingStore().activeCount,
  experimental: true,  // 新增
},
```

---

## 2. 实验性功能确认弹窗

### 2.1 SessionSidebar 拦截点击

在 `SessionSidebar.vue` 的 nav item 点击处理中，检查 `experimental` 标记：

```vue
<!-- SessionSidebar.vue -->
<script setup lang="ts">
const showExperimentalDialog = ref(false);
const pendingNavId = ref<string | null>(null);

function onNavActivate(itemId: string) {
  const item = nav.items.find(i => i.id === itemId);
  if (item?.experimental) {
    pendingNavId.value = itemId;
    showExperimentalDialog.value = true;
  } else {
    nav.activate(itemId);
  }
}

function confirmExperimental() {
  if (pendingNavId.value) {
    nav.activate(pendingNavId.value);
  }
  showExperimentalDialog.value = false;
  pendingNavId.value = null;
}

function cancelExperimental() {
  showExperimentalDialog.value = false;
  pendingNavId.value = null;
}
</script>

<template>
  <!-- nav icon row -->
  <div v-for="item in visibleNavItems" :key="item.id"
    @click="onNavActivate(item.id)">
    <i :class="item.icon" />
    <!-- experimental badge -->
    <span v-if="item.experimental" class="experimental-badge">
      <i class="pi pi-flask text-[8px]" />
    </span>
  </div>

  <!-- experimental confirmation dialog -->
  <Dialog v-model:visible="showExperimentalDialog" modal :header="t('experimental.title')">
    <p>{{ t('experimental.message', { feature: t(pendingNavItemLabelKey) }) }}</p>
    <div class="flex gap-2 justify-end mt-4">
      <Button :label="t('experimental.cancel')" severity="secondary" @click="cancelExperimental" />
      <Button :label="t('experimental.continue')" @click="confirmExperimental" />
    </div>
  </Dialog>
</template>
```

### 2.2 实验性标记图标

nav item 右下角加一个小烧瓶图标，让用户知道这个功能是实验性的：

```vue
<span v-if="item.experimental" class="absolute -bottom-0.5 -right-0.5 text-[8px] text-amber-500">
  <i class="pi pi-flask" />
</span>
```

### 2.3 记住用户选择（可选）

用户点过"仍要使用"后，后续点击不再弹窗（localStorage 记住）：

```typescript
function onNavActivate(itemId: string) {
  const item = nav.items.find(i => i.id === itemId);
  if (item?.experimental) {
    const dismissed = localStorage.getItem(`experimental:${itemId}:dismissed`);
    if (!dismissed) {
      pendingNavId.value = itemId;
      showExperimentalDialog.value = true;
      return;
    }
  }
  nav.activate(itemId);
}

function confirmExperimental() {
  if (pendingNavId.value) {
    localStorage.setItem(`experimental:${pendingNavId.value}:dismissed`, '1');
    nav.activate(pendingNavId.value);
  }
  showExperimentalDialog.value = false;
  pendingNavId.value = null;
}
```

---

## 3. i18n 四语言

```json
{
  "experimental": {
    "title": "Experimental Feature",
    "message": "{feature} is an experimental feature. It may be unstable or change significantly in future updates.",
    "continue": "Continue anyway",
    "cancel": "Cancel"
  },
  "nav": {
    "superagent": "Superagent"
  }
}
```

四语言：

| 键 | en | zh | ja | ko |
|---|---|---|---|---|
| `experimental.title` | Experimental Feature | 实验性功能 | 実験的機能 | 실험적 기능 |
| `experimental.message` | {feature} is an experimental feature. It may be unstable or change significantly in future updates. | {feature} 是实验性功能，可能不稳定或在未来更新中发生重大变化。 | {feature}は実験的機能です。不安定な場合や、今後のアップデートで大幅に変更される可能性があります。 | {feature}은(는) 실험적 기능입니다. 불안정하거나 향후 업데이트에서 크게 변경될 수 있습니다. |
| `experimental.continue` | Continue anyway | 仍要使用 | それでも使用する | 그래도 사용 |
| `experimental.cancel` | Cancel | 取消 | キャンセル | 취소 |
| `nav.superagent` | Superagent | 超级代理 | スーパーエージェント | 슈퍼에이전트 |

---

## 4. 文件改动

### 修改

| 文件 | 改动 |
|---|---|
| `client/app/stores/nav.ts` | NavItem 类型新增 `experimental?: boolean`；新增 superagent nav item；meetings nav item 加 `experimental: true` |
| `client/app/pages/home/components/nav/SessionSidebar.vue` | nav item 点击拦截（experimental → 弹 Dialog）；实验性标记图标（烧瓶）；确认/取消处理；localStorage 记住选择 |
| `client/app/i18n/locales/{zh,en,ja,ko}.json` | 新增 `experimental.*` 键 + `nav.superagent` 键 |

### 不改

| 文件 | 理由 |
|---|---|
| `client/app/pages/superagent/index.vue` | 页面本身不变——只是被注册到 nav |
| `MeetingListPanel.vue` | 会议面板本身不变 |
| `AssetLibraryPanel.vue` | 资产库不是实验性，不改 |

---

## 5. 验证

```bash
# 1. 类型检查
cd client && pnpm run typecheck

# 2. i18n 对齐
cd client && pnpm run check:i18n

# 3. 手动验证
# a. 左侧栏出现 superagent 图标（pi-bolt）+ 烧瓶标记
# b. 点击 superagent → 弹"实验性功能"对话框
# c. 点"仍要使用" → 展示 superagent 页面
# d. 再次点击 superagent → 不弹（localStorage 记住）
# e. 点击会议 → 弹"实验性功能"对话框
# f. 点"取消" → 不切换，停留在当前页面
# g. 点击资产库 → 不弹（非实验性）→ 正常展示
# h. 四语言文案正确
```

---

## 6. 风险

| 风险 | 缓解 |
|---|---|
| superagent 页面可能依赖路由参数（`/superagent` 路由） | 检查 `index.vue` 是否依赖 `useRoute()`——如果是，nav component 需要适配为 sidebar 内嵌 |
| localStorage 被清除后再次弹窗 | 这是合理行为——用户清缓存后需要重新确认 |
| 会议的 badge（activeCount）在弹窗期间不显示 | badge 在 nav icon 上显示（与弹窗无关）；弹窗只拦截点击后的面板切换 |
| 实验性功能后续转正式 | 移除 `experimental: true` 标记即可——弹窗自动不再出现 |
