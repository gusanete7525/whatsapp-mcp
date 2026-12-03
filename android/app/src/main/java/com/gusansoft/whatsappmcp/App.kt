package com.gusansoft.whatsappmcp

import android.app.Application

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Store.init(this)
        Notifs.createChannels(this)
        Bridge.init(this)
    }
}
