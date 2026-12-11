/*
From Uiverse.io by AmIt-DasIT - https://uiverse.io/AmIt-DasIT/stale-snail-53
MIT License, Copyright (c) AmIt-DasIT (AmitDas)

React/TypeScript adaptation: the original toggled the flip with a hidden checkbox; here the flip is
component state (`flipped`) so the form can drive it from real auth events. Classes are prefixed
`nm-login`/`nm-*` and scoped under `.nm-login` so they cannot collide with anything already here.
The front face hosts the project's existing sign-in form, so authentication is the real one.
*/
import { useState, type ReactNode } from 'react'

import './neumorphic-login-form.css'

type Props = {
  children: ReactNode
  back?: ReactNode
  frontTitle?: string
  backTitle?: string
  frontSwitchLabel?: string
  backSwitchLabel?: string
}

export function NeumorphicLoginForm({
  children,
  back,
  frontTitle = 'Login',
  backTitle = 'Recover access',
  frontSwitchLabel = 'Forgot / lost access?',
  backSwitchLabel = 'Back to sign in',
}: Props) {
  const [flipped, setFlipped] = useState(false)

  return (
    <div className='nm-login relative'>
      <div className={`nm-login__form${flipped ? ' is-flipped' : ''}`}>
        <section
          className='nm-login__face'
          aria-hidden={flipped}
          // the hidden face must not be reachable by keyboard or screen readers
          inert={flipped ? true : undefined}
        >
          <div className='nm-login__title'>{frontTitle}</div>
          {children}
          {back ? (
            <button
              type='button'
              className='nm-login__switch'
              onClick={() => setFlipped(true)}
            >
              <b>{frontSwitchLabel}</b>
            </button>
          ) : null}
        </section>

        <section
          className='nm-login__face nm-login__back'
          aria-hidden={!flipped}
          inert={flipped ? undefined : true}
        >
          <div className='nm-login__title'>{backTitle}</div>
          {back}
          <button
            type='button'
            className='nm-login__switch'
            onClick={() => setFlipped(false)}
          >
            <b>{backSwitchLabel}</b>
          </button>
        </section>
      </div>
      <p className='nm-login__credit'>
        Neumorphic form from Uiverse.io by AmIt-DasIT — MIT License
      </p>
    </div>
  )
}
