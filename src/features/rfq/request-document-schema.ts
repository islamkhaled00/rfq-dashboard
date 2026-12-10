import { z } from 'zod'

export const editorDocumentSchema = z.object({
  fields: z.object({
    title: z.string().max(20000),
    company: z.string().max(20000),
    phone: z.string().max(20000),
    email: z.string().max(20000),
    expiry: z.string().max(32),
    reference: z.string().max(256),
    status: z.string().max(32),
    publication: z.string().max(32),
    'delivery-location': z.string().max(20000),
    'delivery-terms': z.string().max(20000),
  }),
  attachmentManifest: z
    .array(
      z.object({
        slot: z.number().int().min(0).max(2),
        name: z.string().max(256),
        size: z.number().int().min(0).max(10485760),
        type: z.string().max(256),
        sha256: z.string().regex(/^[a-f0-9]{64}$/),
      })
    )
    .max(3)
    .optional(),
  html: z.string().max(60000),
  sectors: z.array(z.string().max(20000)).max(200),
})
export type EditorDocument = z.infer<typeof editorDocumentSchema>
