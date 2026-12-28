import { build } from './generator.js'
import { fileURLToPath } from 'node:url'

build(fileURLToPath(new URL('..', import.meta.url)))
