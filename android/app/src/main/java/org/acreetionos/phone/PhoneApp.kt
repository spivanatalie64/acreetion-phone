package org.acreetionos.phone

import android.app.Application

class PhoneApp : Application() {
    override fun onCreate() {
        super.onCreate()
        // Build the graph once at process start so broadcast receivers share it.
        AppGraph.get(this)
    }
}
