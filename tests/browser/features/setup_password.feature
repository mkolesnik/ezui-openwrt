@smoke
Feature: First-run password page
  Scenario: Setup page shows password controls and live rules
    When I open the password setup page
    Then I should reach the password setup page
    And the heading should be "Configure password"
    And I should not see "Same password as Expert Mode"
    And new and repeat password fields should each have a show-password control
    When I type a weak setup password
    Then the 8 character, number, and special-character rules should update immediately
    And unmet rules should show a dark-red X
    And the repeat field should report whether the passwords match
    When I type a strong matching setup password
    Then all setup password rules should show as met

  Scenario: Setup password applies and closes first run
    When I open the password setup page
    And I submit a strong matching setup password
    Then the root password should be set
    And the setup page should no longer be available
