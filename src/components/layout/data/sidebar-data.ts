import {
  Bell,
  Building2,
  FileText,
  LayoutDashboard,
  Monitor,
  Palette,
  Settings,
  ShieldCheck,
  UserCog,
  Wrench,
} from 'lucide-react'
import { type SidebarData } from '../types'

/**
 * Production navigation for RFQ Desk (beta.1.1).
 *
 * The template's demonstration surfaces — Tasks, Apps, Chats, Users, the Auth and Errors
 * galleries, Help Center, billing and team switching — are gone from the visible shell. Their
 * routes still exist for compatibility, but they are not product navigation. The procurement
 * workflow itself lives in the RFQ workspace at /rfq, which has its own navigation.
 */
export const sidebarData: SidebarData = {
  user: {
    name: 'RFQ Desk',
    email: 'جلسة محلية',
    avatar: '',
  },
  teams: [
    {
      name: 'RFQ Desk',
      logo: ShieldCheck,
      plan: 'منصة إدارة الطلبات',
    },
  ],
  navGroups: [
    {
      title: 'RFQ Desk',
      items: [
        {
          title: 'Overview',
          url: '/',
          icon: LayoutDashboard,
        },
        {
          title: 'طلبات عروض الأسعار',
          url: '/rfq',
          icon: FileText,
        },
        {
          title: 'طلبات الموردين',
          url: '/supplier-requests',
          icon: Building2,
        },
      ],
    },
    {
      title: 'الحساب',
      items: [
        {
          title: 'Settings',
          icon: Settings,
          items: [
            { title: 'Profile', url: '/settings', icon: UserCog },
            { title: 'Account', url: '/settings/account', icon: Wrench },
            { title: 'Appearance', url: '/settings/appearance', icon: Palette },
            {
              title: 'Notifications',
              url: '/settings/notifications',
              icon: Bell,
            },
            { title: 'Display', url: '/settings/display', icon: Monitor },
          ],
        },
      ],
    },
  ],
}
