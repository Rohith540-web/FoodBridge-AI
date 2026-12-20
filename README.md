# FoodBridge AI
### An Intelligent Surplus Food Management and Redistribution Platform

## 1. Project Overview

FoodBridge AI is an intelligent platform designed to reduce surplus food wastage through coordinated food redistribution. It connects food donors, recipients, and volunteers through a centralized system that manages donation matching, transportation, delivery coordination, location tracking, and QR-based verification.

## 2. Problem Statement

Existing food redistribution processes often depend on phone calls, WhatsApp messages, spreadsheets, and manually arranged transportation. These methods create difficulties in identifying suitable recipients, prioritizing urgent requests, assigning volunteers, coordinating collection and delivery, tracking transportation, and confirming successful handovers.

The absence of a centralized coordination and recovery mechanism can lead to delays, communication gaps, and inefficient food redistribution.

## 3. Proposed Solution

FoodBridge AI provides an integrated platform that manages the complete redistribution process using intelligent priority-based matching, flexible transportation options, volunteer coordination, location-based tracking, and QR verification.

## 4. Key Features

### 4.1 Smart Priority-Based Donation Matching
Matches available food donations with suitable recipients by considering food quantity, availability, recipient urgency, location, and transportation feasibility.

### 4.2 Multiple Transportation Options
Supports three flexible transportation methods:

- **Donor Self-Transport:** Donors arrange and transport food directly to the recipient.
- **Volunteer-Based Delivery:** Registered volunteers collect food from donors and deliver it to recipients.
- **Recipient Self-Collection:** Recipients arrange their own transportation and collect food directly from the donor.

### 4.3 Intelligent Volunteer Assignment
Coordinates volunteers based on availability, location, delivery urgency, and transportation feasibility. Assigned volunteers can view their delivery tasks through the volunteer dashboard.

### 4.4 Automatic Reassignment and Recovery
When an assigned volunteer cannot complete a delivery, the recovery mechanism supports identifying and reassigning the task to another suitable volunteer.

### 4.5 Live Location Tracking
Uses location-based services and interactive maps to support donor, recipient, and volunteer coordination during collection and delivery. Location information helps participants understand delivery progress.

### 4.6 QR-Based Collection and Delivery Verification
Generates QR codes for relevant donation or delivery transactions. During collection or handover, the authorized participant scans the QR code. The system validates the associated transaction and updates its verification or delivery status.

### 4.7 Donation Reservations and Food Requests
Allows donors to publish available surplus food and recipients to browse, request, and reserve suitable donations.

### 4.8 Volunteer Dashboard
Provides volunteers with assigned delivery tasks, relevant collection and delivery information, and delivery status updates.

### 4.9 Centralized Admin Dashboard
Provides administrators with centralized control over platform activities, including:

- User registration and account verification.
- Donor, recipient, and volunteer management.
- Donation, request, and reservation monitoring.
- Volunteer assignment and delivery monitoring.
- Overall platform activity management.

### 4.10 Notifications
Supports communication and updates related to donation requests, reservations, and delivery activities.

## 5. System Workflow

1. Donors register and publish surplus food details.
2. Recipients register and submit food requests.
3. The matching module identifies suitable recipients based on priority and relevant conditions.
4. The donation is requested or reserved.
5. A transportation method is selected: donor self-transport, volunteer delivery, or recipient self-collection.
6. For volunteer delivery, a suitable volunteer is assigned.
7. Location services support collection and delivery coordination.
8. QR scanning verifies the relevant food collection or handover.
9. The transaction status is updated after successful verification.
10. If a volunteer cannot complete a task, the recovery mechanism supports reassignment.

## 6. Technical Stack

| Component | Technology |
|---|---|
| Programming Language | Python |
| Backend | Django 5 |
| Frontend | HTML5, CSS3, JavaScript |
| Database | PostgreSQL, SQLite |
| AI and Data Processing | Scikit-learn, Pandas, NumPy |
| Maps and Location | Leaflet, OpenStreetMap, Nominatim |
| QR Code Generation | Python QRCode |
| Image Processing | Pillow |
| Application Server | Gunicorn |
| Static File Management | WhiteNoise |
| Database Connectivity | psycopg2-binary, dj-database-url |
| Deployment | Render |

## 7. Project Structure

- `users/` – User accounts, roles, and profiles.
- `donations/` – Food donation management.
- `ngo/` – Recipient requests, reservations, and QR verification.
- `volunteer/` – Volunteer assignment and delivery coordination.
- `ai_module/` – AI-related matching and processing.
- `dashboard/` – Role-based dashboards.
- `notifications/` – Notification management.
- `foodbridge_project/` – Main Django configuration.

## 8. Installation and Setup

**Clone the repository:**

```bash
git clone https://github.com/Rohith540-web/FoodBridge-AI.git
cd FoodBridge-AI
```

**Install dependencies:**

```bash
pip install -r requirements.txt
```

**Apply database migrations:**

```bash
python manage.py migrate
```

**Start the development server:**

```bash
python manage.py runserver
```

Configure the required environment variables before running the application.

## 9. Live Application

**Deployed Application:**  
https://foodbridge-ai-ba9m.onrender.com/

**GitHub Repository:**  
https://github.com/Rohith540-web/FoodBridge-AI

## 10. Sustainable Development Goals

- **SDG 2:** Zero Hunger
- **SDG 11:** Sustainable Cities and Communities
- **SDG 12:** Responsible Consumption and Production
- **SDG 13:** Climate Action
- **SDG 17:** Partnerships for the Goals

## 11. License

This project is licensed under the GNU General Public License v3.0 (GPL-3.0). Refer to the `LICENSE` file for details.
